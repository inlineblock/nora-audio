import Foundation
import Metal
import Accelerate
import Dispatch

// Apple-silicon architecture probe, not Nora's signed fixed-point DSP path.
let metalSource = """
#include <metal_stdlib>
using namespace metal;
struct MixShape { uint samples, stride, tracks, variants; };
kernel void mix_tracks(device const float *input [[buffer(0)]],
                       device const float *gains [[buffer(1)]],
                       device const uint *offsets [[buffer(2)]],
                       device float *output [[buffer(3)]],
                       constant MixShape &shape [[buffer(4)]],
                       uint gid [[thread_position_in_grid]]) {
    if (gid >= shape.samples * shape.variants) return;
    uint variant = gid / shape.samples;
    uint frame = gid - variant * shape.samples;
    float sum = 0.0f;
    for (uint track = 0; track < shape.tracks; ++track) {
        uint layer = variant * shape.tracks + track;
        uint at = track * shape.stride + offsets[layer] + frame;
        sum = fma(input[at], gains[layer], sum);
    }
    output[gid] = sum;
}
struct FirShape { uint samples, taps, reserved0, reserved1; };
kernel void direct_fir(device const float *input [[buffer(0)]],
                       device const float *weights [[buffer(1)]],
                       device float *output [[buffer(3)]],
                       constant FirShape &shape [[buffer(4)]],
                       uint gid [[thread_position_in_grid]]) {
    if (gid >= shape.samples) return;
    float value = 0.0f;
    for (uint tap = 0; tap < shape.taps; ++tap) {
        value = fma(input[gid + tap], weights[tap], value);
    }
    output[gid] = value;
}
"""

@inline(__always) func now() -> UInt64 { DispatchTime.now().uptimeNanoseconds }
@inline(__always) func ms(_ start: UInt64) -> Double { Double(now() - start) / 1_000_000 }

enum BenchError: Error, CustomStringConvertible {
    case message(String)
    var description: String {
        switch self { case let .message(value): return value }
    }
}

struct Workload {
    let name: String
    let frames: Int
    let channels: Int
    let tracks: Int
    let variants: Int
    let taps: Int
    var samples: Int { frames * channels }
    var outputs: Int { samples * variants }
    var isMix: Bool { taps == 0 }
    var sourceStride: Int { isMix ? samples + 1_024 : samples + taps - 1 }
    var multiplies: Int { outputs * (isMix ? tracks : taps) }
    var params: [UInt32] {
        isMix ? [UInt32(samples), UInt32(sourceStride), UInt32(tracks), UInt32(variants)]
              : [UInt32(samples), UInt32(taps), 0, 0]
    }

    static func named(_ name: String) throws -> Workload {
        switch name {
        case "short_mix":
            return Workload(name: name, frames: 12_000, channels: 2, tracks: 4, variants: 1, taps: 0)
        case "bulk_mix":
            return Workload(name: name, frames: 384_000, channels: 2, tracks: 24, variants: 1, taps: 0)
        case "variants":
            return Workload(name: name, frames: 192_000, channels: 2, tracks: 24, variants: 8, taps: 0)
        case "fir127":
            return Workload(name: name, frames: 144_000, channels: 1, tracks: 1, variants: 1, taps: 127)
        case "fir1024":
            return Workload(name: name, frames: 192_000, channels: 1, tracks: 1, variants: 1, taps: 1024)
        default: throw BenchError.message("unknown workload: \(name)")
        }
    }
}

struct Fixture {
    let shape: Workload
    let source: [Float]
    let weights: [Float]
    let offsets: [UInt32]
    var inputBytes: Int { source.count * 4 + weights.count * 4 + offsets.count * 4 }
    var outputBytes: Int { shape.outputs * 4 }

    init(_ shape: Workload) {
        self.shape = shape
        var state: UInt32 = 0xa823b004
        var samples = [Float]()
        samples.reserveCapacity(shape.sourceStride * shape.tracks)
        for _ in 0..<(shape.sourceStride * shape.tracks) {
            state = state &* 1_664_525 &+ 1_013_904_223
            let sample = Float(Int((state >> 8) & 0x007f_ffff) - 0x0040_0000) / Float(0x0040_0000)
            samples.append(sample * 0.25)
        }
        self.source = samples
        var gains = [Float]()
        var trims = [UInt32]()
        if shape.isMix {
            for variant in 0..<shape.variants {
                for track in 0..<shape.tracks {
                    gains.append(Float(0.15 + Double((variant + track * 3) % 17) / 20.0) / Float(shape.tracks))
                    // Stereo-trim by exact sample-frame offsets. No temp clip.
                    trims.append(UInt32(2 * (127 + variant * 17 + track * 3)))
                }
            }
        } else {
            // A deterministic synthetic, non-symmetric decaying IR.
            var norm: Float = 0
            for i in 0..<shape.taps {
                let at = Double(i)
                let tap = Float(exp(-5.0 * at / Double(shape.taps)) * cos(0.271 * at))
                gains.append(tap)
                norm += abs(tap)
            }
            gains = gains.map { $0 / norm }
            trims = [0]
        }
        self.weights = gains
        self.offsets = trims
    }
}

func cpuRender(_ input: Fixture, variantParallel: Bool) -> [Float] {
    let shape = input.shape
    var result = [Float](repeating: 0, count: shape.outputs)
    result.withUnsafeMutableBufferPointer { out in
        let outputBase = out.baseAddress!
        input.source.withUnsafeBufferPointer { source in
            input.weights.withUnsafeBufferPointer { weights in
                if shape.isMix {
                    let render: (Int) -> Void = { variant in
                        let dst = outputBase + variant * shape.samples
                        for track in 0..<shape.tracks {
                            let layer = variant * shape.tracks + track
                            let start = track * shape.sourceStride + Int(input.offsets[layer])
                            var gain = weights[layer]
                            vDSP_vsma(source.baseAddress! + start, 1, &gain, dst, 1, dst, 1,
                                       vDSP_Length(shape.samples))
                        }
                    }
                    if variantParallel && shape.variants > 1 {
                        // Each task owns a disjoint output span; inputs are read-only.
                        DispatchQueue.concurrentPerform(iterations: shape.variants, execute: render)
                    } else {
                        for variant in 0..<shape.variants { render(variant) }
                    }
                } else {
                    vDSP_conv(source.baseAddress!, 1, weights.baseAddress!, 1,
                               out.baseAddress!, 1, vDSP_Length(shape.samples), vDSP_Length(shape.taps))
                }
            }
        }
    }
    return result
}

struct DeviceBuffers {
    let source: MTLBuffer
    let weights: MTLBuffer
    let offsets: MTLBuffer
    let output: MTLBuffer
}

final class GPU {
    let device: MTLDevice
    let queue: MTLCommandQueue
    let pipeline: MTLComputePipelineState
    let setupMs: Double

    init(_ shape: Workload) throws {
        let start = now()
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue() else {
            throw BenchError.message("No available Apple Metal compute device")
        }
        let options = MTLCompileOptions()
        if #available(macOS 15.0, *) {
            options.mathMode = .safe
        } else {
            options.fastMathEnabled = false
        }
        let library = try device.makeLibrary(source: metalSource, options: options)
        guard let function = library.makeFunction(name: shape.isMix ? "mix_tracks" : "direct_fir") else {
            throw BenchError.message("Missing Metal kernel")
        }
        self.device = device
        self.queue = queue
        self.pipeline = try device.makeComputePipelineState(function: function)
        self.setupMs = ms(start)
    }

    func copyBuffer<T>(_ array: [T]) throws -> MTLBuffer {
        try array.withUnsafeBytes { raw in
            guard let buffer = device.makeBuffer(bytes: raw.baseAddress!, length: raw.count, options: .storageModeShared) else {
                throw BenchError.message("Could not allocate shared input buffer")
            }
            return buffer
        }
    }

    func upload(_ input: Fixture) throws -> DeviceBuffers {
        let source = try copyBuffer(input.source)
        let weights = try copyBuffer(input.weights)
        let offsets = try copyBuffer(input.offsets)
        guard let output = device.makeBuffer(length: input.outputBytes, options: .storageModeShared) else {
            throw BenchError.message("Could not allocate shared output buffer")
        }
        return DeviceBuffers(source: source, weights: weights, offsets: offsets, output: output)
    }

    func render(_ input: Fixture, resident: DeviceBuffers?) throws -> ([Float], [String: Any]) {
        let start = now()
        let buffers = try resident ?? upload(input)
        let copyMs = ms(start)
        let params = input.shape.params
        let encodeStart = now()
        guard let command = queue.makeCommandBuffer(), let encoder = command.makeComputeCommandEncoder() else {
            throw BenchError.message("Could not create command buffers")
        }
        encoder.setComputePipelineState(pipeline)
        encoder.setBuffer(buffers.source, offset: 0, index: 0)
        encoder.setBuffer(buffers.weights, offset: 0, index: 1)
        encoder.setBuffer(buffers.offsets, offset: 0, index: 2)
        encoder.setBuffer(buffers.output, offset: 0, index: 3)
        params.withUnsafeBytes { bytes in
            encoder.setBytes(bytes.baseAddress!, length: bytes.count, index: 4)
        }
        let threads = min(256, pipeline.maxTotalThreadsPerThreadgroup)
        encoder.dispatchThreads(MTLSize(width: input.shape.outputs, height: 1, depth: 1),
                                threadsPerThreadgroup: MTLSize(width: threads, height: 1, depth: 1))
        encoder.endEncoding()
        command.commit()
        let encodeMs = ms(encodeStart)
        let waitStart = now()
        command.waitUntilCompleted()
        let waitMs = ms(waitStart)
        if command.status != .completed {
            throw BenchError.message("Metal command failed: \(command.error?.localizedDescription ?? "unknown GPU failure")")
        }
        let readStart = now()
        let pointer = buffers.output.contents().assumingMemoryBound(to: Float.self)
        let result = Array(UnsafeBufferPointer(start: pointer, count: input.shape.outputs))
        let readMs = ms(readStart)
        let total = ms(start)
        let gpuMs = command.gpuEndTime > command.gpuStartTime
            ? (command.gpuEndTime - command.gpuStartTime) * 1_000 : 0
        return (result, ["wall_ms": total, "allocate_upload_copy_ms": copyMs, "encode_submit_ms": encodeMs,
                         "wait_ms": waitMs, "gpu_execution_ms": gpuMs, "readback_copy_ms": readMs,
                         "device_allocated_bytes_sample": device.currentAllocatedSize])
    }
}

func witness(_ output: [Float]) -> Double {
    Double(output[0]) + Double(output[output.count/3]) + Double(output[output.count-1])
}

func quality(_ a: [Float], _ b: [Float]) -> [String: Any] {
    var peak = 0.0
    var squares = 0.0
    var different = 0
    var nonfinite = 0
    for i in a.indices {
        let error = abs(Double(a[i]) - Double(b[i]))
        if !error.isFinite { nonfinite += 1; continue }
        peak = max(peak, error)
        squares += error * error
        if a[i].bitPattern != b[i].bitPattern { different += 1 }
    }
    let rms = sqrt(squares / Double(a.count))
    return ["samples": a.count, "different_float_codes": different, "non_finite": nonfinite,
            "maximum_absolute_pcm_fullscale": peak, "rms_pcm_fullscale": rms,
            "pass": nonfinite == 0 && peak <= 2e-6 && rms <= 2e-7]
}

func run() throws {
    let arguments = CommandLine.arguments
    guard arguments.count == 4, let runs = Int(arguments[3]), (1...12).contains(runs) else {
        throw BenchError.message("usage: nora-metal-ab cpu|cpu_serial|gpu|quality WORKLOAD REPEATS")
    }
    let mode = arguments[1]
    let shape = try Workload.named(arguments[2])
    let fixtureStart = now()
    let fixture = Fixture(shape)
    let fixtureMs = ms(fixtureStart)
    var report: [String: Any] = [
        "mode": mode, "name": shape.name, "frames": shape.frames, "sample_rate": 48000,
        "channels": shape.channels, "tracks": shape.tracks, "variants": shape.variants, "taps": shape.taps,
        "samples": shape.outputs, "multiply_accumulate_terms": shape.multiplies,
        "input_host_bytes": fixture.inputBytes, "output_bytes": fixture.outputBytes,
        "fixture_generation_ms_excluded_from_render": fixtureMs,
    ]
    if mode == "cpu" || mode == "cpu_serial" {
        var timings: [[String: Any]] = []
        for _ in 0..<runs {
            let start = now()
            let output = cpuRender(fixture, variantParallel: mode == "cpu")
            let total = ms(start)
            timings.append(["wall_ms": total, "witness": witness(output)])
        }
        report["method"] = mode == "cpu" && shape.variants > 1 ? "Accelerate vDSP, parallel variants" : "Accelerate vDSP, serial"
        report["renders"] = timings
    } else if mode == "gpu" {
        let gpu = try GPU(shape)
        report["gpu"] = gpu.device.name
        report["metal_unified_memory"] = gpu.device.hasUnifiedMemory
        report["pipeline_and_queue_setup_ms"] = gpu.setupMs
        var all: [[String: Any]] = []
        for _ in 0..<runs {
            let (result, timings) = try gpu.render(fixture, resident: nil)
            var info = timings
            info["witness"] = witness(result)
            all.append(info)
        }
        report["fresh_buffers"] = all
        let allocationStart = now()
        let resident = try gpu.upload(fixture)
        report["resident_buffers_one_time_upload_ms"] = ms(allocationStart)
        var warm: [[String: Any]] = []
        for _ in 0..<runs {
            let (result, timings) = try gpu.render(fixture, resident: resident)
            var info = timings
            info["witness"] = witness(result)
            warm.append(info)
        }
        report["resident_buffers"] = warm
    } else if mode == "quality" {
        let gpu = try GPU(shape)
        let cpu = cpuRender(fixture, variantParallel: true)
        let (metal, _) = try gpu.render(fixture, resident: nil)
        report["quality"] = quality(cpu, metal)
    } else {
        throw BenchError.message("invalid benchmark mode: \(mode)")
    }
    let data = try JSONSerialization.data(withJSONObject: report, options: [.sortedKeys])
    print(String(decoding: data, as: UTF8.self))
}

do {
    try run()
} catch {
    FileHandle.standardError.write(Data(("\(error)\n").utf8))
    exit(1)
}
