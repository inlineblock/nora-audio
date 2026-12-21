import Foundation
import Metal
import Dispatch

// Offline full-tail Float32 convolution experiment, deliberately not Nora DSP.
let source = """
#include <metal_stdlib>
using namespace metal;
struct Shape { uint n, frames, shift, span; };
uint reverse32(uint x) {
    x = ((x & 0x55555555u) << 1) | ((x >> 1) & 0x55555555u);
    x = ((x & 0x33333333u) << 2) | ((x >> 2) & 0x33333333u);
    x = ((x & 0x0f0f0f0fu) << 4) | ((x >> 4) & 0x0f0f0f0fu);
    return (x << 24) | ((x & 0xff00u) << 8) | ((x >> 8) & 0xff00u) | (x >> 24);
}
float2 product(float2 a, float2 b) {
    return float2(a.x*b.x - a.y*b.y, a.x*b.y + a.y*b.x);
}
kernel void fill_complex(device const float *interleaved [[buffer(0)]],
                 device float2 *out [[buffer(1)]],
                 constant Shape &s [[buffer(2)]], uint i [[thread_position_in_grid]]) {
    if (i >= 2*s.n) return;
    uint channel = i / s.n;
    uint index = i & (s.n-1);
    uint reversed = reverse32(index) >> s.shift;
    float value = index < s.frames ? interleaved[2*index+channel] : 0.0f;
    out[channel*s.n + reversed] = float2(value,0.0f);
}
kernel void fft_butterfly(device float2 *values [[buffer(0)]],
                 device const float2 *twiddles [[buffer(1)]],
                 constant Shape &s [[buffer(2)]], uint i [[thread_position_in_grid]]) {
    if (i >= s.n) return;
    uint halfN = s.n / 2;
    uint channel = i / halfN;
    uint logical = i & (halfN-1);
    bool inverse = (s.span & 0x80000000u) != 0u;
    uint halfSpan = s.span & 0x7fffffffu;
    uint within = logical & (halfSpan-1);
    uint left = channel*s.n + (logical-within)*2 + within;
    uint right = left + halfSpan;
    float2 w = twiddles[within * (s.n/(2*halfSpan))];
    if (inverse) w.y = -w.y;
    float2 a = values[left];
    float2 b = product(values[right],w);
    values[left] = a+b;
    values[right] = a-b;
}
kernel void multiply_reverse(device const float2 *a [[buffer(0)]],
                 device const float2 *b [[buffer(1)]], device float2 *out [[buffer(3)]],
                 constant Shape &s [[buffer(2)]], uint i [[thread_position_in_grid]]) {
    if (i >= 2*s.n) return;
    uint index = i & (s.n-1);
    uint channel = i / s.n;
    out[channel*s.n + (reverse32(index) >> s.shift)] = product(a[i],b[i]);
}
kernel void extract_tail(device const float2 *in [[buffer(0)]],
                 device float *interleaved [[buffer(1)]],
                 constant Shape &s [[buffer(2)]], uint i [[thread_position_in_grid]]) {
    if (i >= s.frames*2) return;
    interleaved[i] = in[(i & 1u)*s.n+i/2].x / float(s.n);
}
"""

enum ErrorMessage: Error { case fatal(String) }
@inline(__always) func tick() -> UInt64 { DispatchTime.now().uptimeNanoseconds }
@inline(__always) func elapsed(_ start: UInt64) -> Double { Double(tick()-start)/1e6 }

func readFloat(_ file: String) throws -> [Float] {
    let data = try Data(contentsOf: URL(fileURLWithPath: file))
    guard data.count % 16 == 0 else { throw ErrorMessage.fatal("expected interleaved stereo float64 bytes") }
    return data.withUnsafeBytes { bytes in
        (0..<(bytes.count/8)).map { index in
            Float(Double(bitPattern: UInt64(littleEndian:
                bytes.loadUnaligned(fromByteOffset: index*8, as: UInt64.self))))
        }
    }
}

struct Fixture {
    let input: [Float]
    let ir: [Float]
    let outputFrames: Int
    let n: Int
    let shift: UInt32
    init(input: [Float], ir: [Float]) {
        precondition(!input.isEmpty && !ir.isEmpty)
        self.input = input
        self.ir = ir
        self.outputFrames = input.count/2 + ir.count/2 - 1
        var n = 1
        var bits = 0
        while n < outputFrames { n *= 2; bits += 1 }
        self.n = n
        self.shift = UInt32(32-bits)
    }
}
struct Buffers {
    let input: MTLBuffer, ir: MTLBuffer, x: MTLBuffer, h: MTLBuffer, y: MTLBuffer, out: MTLBuffer
}
final class FFTGPU {
    let device: MTLDevice
    let queue: MTLCommandQueue
    let kernels: [String: MTLComputePipelineState]
    let twiddles: MTLBuffer
    let setupMs: Double

    init(fixture: Fixture) throws {
        let begin = tick()
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue() else {
            throw ErrorMessage.fatal("no Metal device")
        }
        self.device = device
        self.queue = queue
        let options = MTLCompileOptions()
        if #available(macOS 15.0, *) { options.mathMode = .safe }
        else { options.fastMathEnabled = false }
        let lib = try device.makeLibrary(source: source, options: options)
        var kernels = [String: MTLComputePipelineState]()
        for name in ["fill_complex", "fft_butterfly", "multiply_reverse", "extract_tail"] {
            guard let function = lib.makeFunction(name: name) else { throw ErrorMessage.fatal("missing kernel") }
            kernels[name] = try device.makeComputePipelineState(function: function)
        }
        self.kernels = kernels
        var table = [SIMD2<Float>]()
        table.reserveCapacity(fixture.n/2)
        for i in 0..<(fixture.n/2) {
            let angle = -2.0 * Double.pi * Double(i) / Double(fixture.n)
            table.append(SIMD2(Float(cos(angle)),Float(sin(angle))))
        }
        self.twiddles = try table.withUnsafeBytes { raw in
            guard let buffer = device.makeBuffer(bytes: raw.baseAddress!, length: raw.count, options: .storageModeShared) else {
                throw ErrorMessage.fatal("twiddle allocation failed")
            }
            return buffer
        }
        self.setupMs = elapsed(begin)
    }
    func upload(_ floats: [Float]) throws -> MTLBuffer {
        try floats.withUnsafeBytes { raw in
            guard let buffer = device.makeBuffer(bytes: raw.baseAddress!, length: raw.count, options: .storageModeShared) else {
                throw ErrorMessage.fatal("input allocation failed")
            }
            return buffer
        }
    }
    func allocate(_ count: Int) throws -> MTLBuffer {
        guard let buffer = device.makeBuffer(length: count, options: .storageModeShared) else {
            throw ErrorMessage.fatal("work buffer allocation failed")
        }
        return buffer
    }
    func claim(_ f: Fixture) throws -> Buffers {
        let complexBytes = f.n*2*8
        return try Buffers(input: upload(f.input), ir: upload(f.ir), x: allocate(complexBytes),
                           h: allocate(complexBytes), y: allocate(complexBytes),
                           out: allocate(f.outputFrames*2*4))
    }
    func stage(_ encoder: MTLComputeCommandEncoder, _ name: String, _ shape: [UInt32], _ threads: Int,
               _ a: MTLBuffer, _ b: MTLBuffer, _ c: MTLBuffer? = nil) {
        let pipeline = kernels[name]!
        encoder.setComputePipelineState(pipeline)
        encoder.setBuffer(a, offset: 0, index: 0)
        encoder.setBuffer(b, offset: 0, index: 1)
        if let c = c { encoder.setBuffer(c, offset: 0, index: 3) }
        shape.withUnsafeBytes { raw in encoder.setBytes(raw.baseAddress!, length: raw.count, index: 2) }
        encoder.dispatchThreads(MTLSize(width: threads, height: 1, depth: 1),
                                threadsPerThreadgroup: MTLSize(width: min(256,pipeline.maxTotalThreadsPerThreadgroup),height:1,depth:1))
        // Each radix-2 stage consumes the preceding dispatch's in-place output.
        encoder.memoryBarrier(scope: .buffers)
    }
    func fill(_ encoder: MTLComputeCommandEncoder, _ f: Fixture, _ input: MTLBuffer, _ out: MTLBuffer, _ frameCount: Int) {
        stage(encoder,"fill_complex",[UInt32(f.n),UInt32(frameCount),f.shift,0],f.n*2,input,out)
    }
    func fft(_ encoder: MTLComputeCommandEncoder, _ f: Fixture, _ values: MTLBuffer, inverse: Bool) {
        var half: UInt32 = 1
        while half < UInt32(f.n) {
            let marker = inverse ? half | 0x8000_0000 : half
            stage(encoder,"fft_butterfly",[UInt32(f.n),0,f.shift,marker],f.n,values,twiddles)
            half *= 2
        }
    }
    func makeCommand() throws -> (MTLCommandBuffer,MTLComputeCommandEncoder) {
        guard let command = queue.makeCommandBuffer(), let encoder = command.makeComputeCommandEncoder() else {
            throw ErrorMessage.fatal("command allocation failed")
        }
        return (command,encoder)
    }
    func complete(_ command: MTLCommandBuffer) throws {
        command.waitUntilCompleted()
        if command.status != .completed {
            throw ErrorMessage.fatal("Metal failed: \(command.error?.localizedDescription ?? "unknown error")")
        }
    }
    func prepare(_ f: Fixture, _ b: Buffers) throws -> Double {
        let begin = tick()
        let (command, encoder) = try makeCommand()
        fill(encoder,f,b.ir,b.h,f.ir.count/2)
        fft(encoder,f,b.h,inverse:false)
        encoder.endEncoding()
        command.commit()
        try complete(command)
        return elapsed(begin)
    }
    func render(_ f: Fixture, resident: Buffers?) throws -> ([Float],[String:Any]) {
        let begin = tick()
        let b = try resident ?? claim(f)
        let copyMs = elapsed(begin)
        let encodeBegin = tick()
        let (command, encoder) = try makeCommand()
        if resident == nil {
            fill(encoder,f,b.ir,b.h,f.ir.count/2)
            fft(encoder,f,b.h,inverse:false)
        }
        fill(encoder,f,b.input,b.x,f.input.count/2)
        fft(encoder,f,b.x,inverse:false)
        stage(encoder,"multiply_reverse",[UInt32(f.n),0,f.shift,0],f.n*2,b.x,b.h,b.y)
        fft(encoder,f,b.y,inverse:true)
        stage(encoder,"extract_tail",[UInt32(f.n),UInt32(f.outputFrames),f.shift,0],f.outputFrames*2,b.y,b.out)
        encoder.endEncoding()
        command.commit()
        let submitMs = elapsed(encodeBegin)
        let wait = tick()
        try complete(command)
        let waitMs = elapsed(wait)
        let read = tick()
        let result = Array(UnsafeBufferPointer(start:b.out.contents().assumingMemoryBound(to:Float.self),
                                               count:f.outputFrames*2))
        let readMs = elapsed(read)
        let total = elapsed(begin)
        let gpu = max(0,(command.gpuEndTime-command.gpuStartTime)*1000)
        return (result,["wall_ms":total,"allocate_upload_copy_ms":copyMs,"encode_submit_ms":submitMs,
                        "wait_ms":waitMs,"gpu_execution_ms":gpu,"readback_copy_ms":readMs,
                        "device_allocated_bytes_sample":device.currentAllocatedSize])
    }
}

func run() throws {
    let args = CommandLine.arguments
    guard args.count == 6, let runs = Int(args[5]), (1...12).contains(runs) else {
        throw ErrorMessage.fatal("nora-metal-fft dry.f64 ir.f64 fresh.f32 resident.f32 repeats")
    }
    let load = tick()
    let fixture = try Fixture(input: readFloat(args[1]),ir: readFloat(args[2]))
    let loadMs = elapsed(load)
    let gpu = try FFTGPU(fixture:fixture)
    var fresh = [[String:Any]]()
    var f = [Float]()
    for _ in 0..<runs {
        let (out,stats) = try gpu.render(fixture,resident:nil)
        f = out
        fresh.append(stats)
    }
    let upload = tick()
    let resident = try gpu.claim(fixture)
    let uploadMs = elapsed(upload)
    let prepareMs = try gpu.prepare(fixture,resident)
    var warm = [[String:Any]]()
    var w = [Float]()
    for _ in 0..<runs {
        let (out,stats) = try gpu.render(fixture,resident:resident)
        w = out
        warm.append(stats)
    }
    try f.withUnsafeBytes { try Data($0).write(to: URL(fileURLWithPath:args[3])) }
    try w.withUnsafeBytes { try Data($0).write(to: URL(fileURLWithPath:args[4])) }
    let report:[String:Any] = ["gpu":gpu.device.name,"fft_frames":fixture.n,
        "output_frames":fixture.outputFrames,"disk_input_and_f32_conversion_ms":loadMs,
        "pipeline_and_twiddle_setup_ms":gpu.setupMs,"resident_buffer_upload_ms":uploadMs,
        "resident_ir_prepare_ms":prepareMs,"fresh_buffers":fresh,"resident_buffers":warm]
    print(String(decoding:try JSONSerialization.data(withJSONObject:report,options:[.sortedKeys]),as:UTF8.self))
}

do { try run() }
catch {
    FileHandle.standardError.write(Data(("\(error)\n").utf8))
    exit(1)
}
