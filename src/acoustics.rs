// Offline, block-invariant acoustics on normalized binary64 stereo frames.
// This module never clips or requantizes audio and does no file I/O.
use crate::audio::MAX_FRAMES;
use crate::effects::MAX_BLOCK_FRAMES;


pub type Frame = (f64, f64);
pub const MAX_IMPULSE_FRAMES: usize = 262144;
const DIRECT_TAPS: usize = 64;
const MAX_INPUT_LEVEL: f64 = 131072.0;
pub(crate) const MAX_IMPULSE_TAP: f64 = 8.0;
const SILENCE: Frame = (0.0, 0.0);
const TAU: f64 = 6.283185307179586;

#[inline(always)]
fn add(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) + (b)).to_bits())
}
#[inline(always)]
fn sub(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) - (b)).to_bits())
}
#[inline(always)]
fn mul(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) * (b)).to_bits())
}
#[inline(always)]
fn div(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) / (b)).to_bits())
}

fn validate_rate(rate: u32) -> Result<(), &'static str> {
    if rate < 8000 || rate > 96000 { return Err("acoustics require 8000..96000 Hz"); }
    Ok(())
}

fn valid_sample(sample: f64) -> bool {
    sample.is_finite() && sample.abs() <= MAX_INPUT_LEVEL
}

pub(crate) fn valid_frame(frame: Frame) -> bool {
    valid_sample(frame.0) && valid_sample(frame.1)
}

#[derive(Clone, Copy)]
struct Complex {
    re: f64,
    im: f64,
}

const ZERO: Complex = Complex { re: 0.0, im: 0.0 };

#[inline(always)]
fn plus(a: Complex, b: Complex) -> Complex {
    Complex { re: add(a.re, b.re), im: add(a.im, b.im) }
}

#[inline(always)]
fn minus(a: Complex, b: Complex) -> Complex {
    Complex { re: sub(a.re, b.re), im: sub(a.im, b.im) }
}

#[inline(always)]
fn times(a: Complex, b: Complex) -> Complex {
    Complex { re: sub(mul(a.re, b.re), mul(a.im, b.im)), im: add(mul(a.re, b.im), mul(a.im, b.re)) }
}

#[inline(always)]
fn conjugate(a: Complex) -> Complex {
    Complex { re: a.re, im: sub(0.0, a.im) }
}

fn table(length: usize) -> Vec<Complex> {
    let mut values = Vec::with_capacity(length / 2);
    let step = div(sub(0.0, TAU), (length as u32) as f64);
    for index in 0..length / 2 {
        let angle = mul((index as u32) as f64, step);
        values.push(Complex { re: angle.cos(), im: angle.sin() });
    }
    values
}

// Radix-2 FFT with precomputed twiddles. The caller owns all allocations.
// A final 1/N is applied while adding the inverse transform to the tail queue.
fn fft(values: &mut [Complex], twiddles: &[Complex], inverse: bool) {
    let length = values.len();
    let mut flipped = 0;
    for index in 1..length {
        let mut bit = length >> 1;
        while (flipped & bit) != 0 {
            flipped ^= bit;
            bit >>= 1;
        }
        flipped ^= bit;
        if index < flipped {
            let temp = values[index];
            values[index] = values[flipped];
            values[flipped] = temp;
        }
    }
    let mut width = 2;
    while width <= length {
        let half = width / 2;
        let stride = length / width;
        let mut first = 0;
        while first < length {
            for offset in 0..half {
                let basis = twiddles[offset * stride];
                let phase = if inverse { conjugate(basis) } else { basis };
                let upper = values[first + offset];
                let lower = times(values[first + offset + half], phase);
                values[first + offset] = plus(upper, lower);
                values[first + offset + half] = minus(upper, lower);
            }
            first += width;
        }
        width *= 2;
    }
}


struct Partition {
    block: usize,
    taps: usize,
    has_signal: bool,
    roots: Vec<Complex>,
    left_ir: Vec<Complex>,
    right_ir: Vec<Complex>,
    spectrum: Vec<Complex>,
}

fn zero_spectrum(frames: usize) -> Vec<Complex> {
    let mut result = Vec::with_capacity(frames);
    for _ in 0..frames { result.push(ZERO); }
    result
}

impl Partition {
    fn new(impulse: &[Frame], block: usize, mono: bool) -> Partition {
        let length = 2 * block;
        let roots = table(length);
        let mut left_ir = zero_spectrum(length);
        let mut right_ir = if mono { Vec::new() } else { zero_spectrum(length) };
        let taps = (impulse.len() - block).min(block);
        for tap in 0..taps {
            let measured = impulse[block + tap];
            left_ir[tap].re = measured.0;
            if !mono { right_ir[tap].re = measured.1; }
        }
        fft(&mut left_ir, &roots, false);
        if !mono { fft(&mut right_ir, &roots, false); }
        Partition { block, taps, has_signal: false, roots, left_ir, right_ir, spectrum: zero_spectrum(length) }
    }

    fn multiply_filters(&mut self) {
        let length = self.spectrum.len();
        if self.right_ir.is_empty() {
            // Shared mono filter: real and imaginary carry independent left/right streams.
            for bin in 0..length {
                self.spectrum[bin] = times(self.spectrum[bin], self.left_ir[bin]);
            }
            return;
        }

        // A single complex FFT encodes two real sequences. Recover each
        // spectrum from conjugate bins, multiply by the measured channel
        // response, then pack the two spectra for a single inverse FFT.
        for bin in 0..=self.block {
            let mirror = if bin == 0 { 0 } else { length - bin };
            let forward = self.spectrum[bin];
            let reflected = conjugate(self.spectrum[mirror]);
            let left = Complex {
                re: mul(0.5, add(forward.re, reflected.re)),
                im: mul(0.5, add(forward.im, reflected.im)),
            };
            let right = Complex {
                re: mul(0.5, sub(forward.im, reflected.im)),
                im: mul(0.5, sub(reflected.re, forward.re)),
            };
            let left = times(left, self.left_ir[bin]);
            let right = times(right, self.right_ir[bin]);
            self.spectrum[bin] = Complex { re: sub(left.re, right.im), im: add(left.im, right.re) };
            if mirror != bin {
                self.spectrum[mirror] = Complex { re: add(left.re, right.im), im: sub(right.re, left.im) };
            }
        }
    }

    fn push(&mut self, sample: Frame, clock: usize, queue: &mut [Frame]) {
        let local = clock & (self.block - 1);
        self.spectrum[local] = Complex { re: sample.0, im: sample.1 };
        if sample.0 != 0.0 || sample.1 != 0.0 { self.has_signal = true; }
        if local + 1 != self.block || !self.has_signal { return; }
        self.has_signal = false;
        let length = self.spectrum.len();
        for bin in self.block..length { self.spectrum[bin] = ZERO; }
        fft(&mut self.spectrum, &self.roots, false);
        self.multiply_filters();
        fft(&mut self.spectrum, &self.roots, true);

        // This IR partition begins at its own block length. When the input
        // block ends at clock, its first possible output belongs at clock+1.
        let gain = div(1.0, (length as u32) as f64);
        let mask = queue.len() - 1;
        for offset in 0..self.block + self.taps - 1 {
            let slot = &mut queue[(clock + 1 + offset) & mask];
            let filtered = self.spectrum[offset];
            slot.0 = add(slot.0, mul(filtered.re, gain));
            slot.1 = add(slot.1, mul(filtered.im, gain));
        }
    }
}

// Admission estimate outside the render loop. Count the worst case
// (nonzero signal), including transform setup, per-block forward/inverse
// butterflies, spectral products, and the direct head for both channels.
pub(crate) fn convolution_budget(
    render_frames: usize, ir_frames: usize, mono: bool, wet: bool,
) -> (usize, usize) {
    let fixed_state = DIRECT_TAPS * 32 + 4096;
    if !wet { return (fixed_state, render_frames); }
    let mut state = fixed_state;
    let mut work = 2 * render_frames * ir_frames.min(DIRECT_TAPS);
    let mut block = DIRECT_TAPS;
    let mut levels = 7; // log2(2 * DIRECT_TAPS)
    let mut pending = 1;
    while block < ir_frames {
        let size = 2 * block;
        let fft_work = block * levels;
        let stored_spectra = if mono { 2 } else { 3 };
        state += 16 * (stored_spectra * size + block) + 256;
        work += fft_work * if mono { 1 } else { 2 };
        work += (render_frames / block) * (2 * fft_work + 2 * size);
        pending = size;
        block *= 2;
        levels += 1;
    }
    (state + pending * 16, work)
}


pub struct Convolver {
    impulse_frames: usize,
    dry: f64,
    wet: f64,
    clock: usize,
    direct: [Frame; DIRECT_TAPS],
    history: [Frame; DIRECT_TAPS],
    partitions: Vec<Partition>,
    pending: Vec<Frame>,
}

impl Convolver {
    // In mono mode only the left field of each IR frame is used, and its
    // measured response is applied to both inputs. Stereo mode is L→L,
    // R→R; cross-ear 2×2 impulse response matrices are not implied.
    pub fn new(
        rate: u32, impulse_rate: u32, impulse: &[Frame], mono: bool, dry: f64, wet: f64,
    ) -> Result<Convolver, &'static str> {
        validate_rate(rate)?;
        if impulse_rate != rate { return Err("reverb impulse rate must match the mix; resample it first"); }
        if impulse.is_empty() || impulse.len() > MAX_IMPULSE_FRAMES {
            return Err("reverb impulse must contain 1..262144 frames");
        }
        if !dry.is_finite() || !wet.is_finite() || dry < 0.0 || dry > 4.0 || wet < 0.0 || wet > 4.0 {
            return Err("reverb dry and wet gains must be finite and in 0..4");
        }

        let mut direct = [SILENCE; DIRECT_TAPS];
        for (tap, sample) in impulse.iter().enumerate() {
            if !sample.0.is_finite() || sample.0.abs() > MAX_IMPULSE_TAP
                || (!mono && (!sample.1.is_finite() || sample.1.abs() > MAX_IMPULSE_TAP)) {
                return Err("reverb impulse contains an invalid sample");
            }
            if tap < DIRECT_TAPS {
                direct[tap] = (sample.0, if mono { sample.0 } else { sample.1 });
            }
        }

        let mut partitions = Vec::new();
        let mut block = DIRECT_TAPS;
        let mut future_frames = 1;
        while block < impulse.len() && wet != 0.0 {
            partitions.push(Partition::new(impulse, block, mono));
            future_frames = 2 * block;
            block *= 2;
        }
        let mut pending = Vec::with_capacity(future_frames);
        for _ in 0..future_frames { pending.push(SILENCE); }
        Ok(Convolver {
            impulse_frames: impulse.len(), dry, wet, clock: 0, direct,
            history: [SILENCE; DIRECT_TAPS], partitions, pending,
        })
    }

    pub fn position(&self) -> usize { self.clock }

    pub fn tail_frames(&self) -> usize {
        if self.wet == 0.0 { 0 } else { self.impulse_frames - 1 }
    }

    fn push(&mut self, sample: Frame) -> Frame {
        let clock = self.clock;
        self.clock += 1;
        if self.wet == 0.0 { return (mul(sample.0, self.dry), mul(sample.1, self.dry)); }

        let pending_slot = clock & (self.pending.len() - 1);
        let mut reverbed = self.pending[pending_slot];
        self.pending[pending_slot] = SILENCE;

        // The head overlaps the very first input sample; FFT partitions only
        // add future samples, so convolution does not insert algorithmic delay.
        let mask = DIRECT_TAPS - 1;
        let index = clock & mask;
        self.history[index] = sample;
        let head_taps = self.impulse_frames.min(DIRECT_TAPS);
        for tap in 0..head_taps {
            let history = self.history[(index + DIRECT_TAPS - tap) & mask];
            reverbed.0 = add(reverbed.0, mul(history.0, self.direct[tap].0));
            reverbed.1 = add(reverbed.1, mul(history.1, self.direct[tap].1));
        }
        for partition in &mut self.partitions {
            partition.push(sample, clock, &mut self.pending);
        }
        (add(mul(sample.0, self.dry), mul(reverbed.0, self.wet)),
         add(mul(sample.1, self.dry), mul(reverbed.1, self.wet)))
    }

    pub fn process_frame(&mut self, sample: Frame) -> Result<Frame, &'static str> {
        if self.clock >= MAX_FRAMES { return Err("reverb timeline exceeds frame budget"); }
        if !valid_frame(sample) { return Err("reverb input contains an invalid sample"); }
        Ok(self.push(sample))
    }

    // Call with adjacent blocks or process_frame calls. To export the tail
    // after the source ends, feed tail_frames() zeros on the same clock.
    pub fn process(&mut self, samples: &mut [Frame]) -> Result<(), &'static str> {
        if samples.len() > MAX_BLOCK_FRAMES || samples.len() > MAX_FRAMES - self.clock {
            return Err("reverb block or timeline exceeds frame budget");
        }
        for sample in &*samples {
            if !valid_frame(*sample) { return Err("reverb input contains an invalid sample"); }
        }
        for sample in samples { *sample = self.push(*sample); }
        Ok(())
    }
}

#[derive(Clone, Copy)]
struct Offset {
    whole: usize,
    fraction: f64,
}

fn delay_offset(frames: f64, rate: u32) -> Result<Offset, &'static str> {
    if !frames.is_finite() || frames < 0.0 || frames > mul(rate as f64, 2.0) {
        return Err("delay must be between zero and two seconds in frames");
    }
    Ok(known_delay_offset(frames))
}

fn known_delay_offset(frames: f64) -> Offset {
    let integral = frames.floor();
    let whole: usize = integral as usize;
    Offset { whole, fraction: sub(frames, integral) }
}


pub struct StereoDelay {
    buffer: Vec<Frame>,
    cursor: usize,
    left: Offset,
    right: Offset,
}

fn delayed_slots(offset: Offset, cursor: usize, length: usize) -> (usize, usize) {
    let recent = if cursor >= offset.whole { cursor - offset.whole } else { cursor + length - offset.whole };
    let older = if recent == 0 { length - 1 } else { recent - 1 };
    (recent, older)
}

fn interpolate(recent: f64, older: f64, fraction: f64) -> f64 {
    add(recent, mul(fraction, sub(older, recent)))
}

fn read_delay(buffer: &[Frame], cursor: usize, left: Offset, right: Offset) -> Frame {
    let (left_recent, left_older) = delayed_slots(left, cursor, buffer.len());
    let (right_recent, right_older) = delayed_slots(right, cursor, buffer.len());
    (interpolate(buffer[left_recent].0, buffer[left_older].0, left.fraction),
     interpolate(buffer[right_recent].1, buffer[right_older].1, right.fraction))
}

// Only called with finite, causal offsets from an admitted modulated ring.
pub(crate) fn read_variable_delay(buffer: &[Frame], cursor: usize, left: f64, right: f64) -> Frame {
    read_delay(buffer, cursor, known_delay_offset(left), known_delay_offset(right))
}

impl StereoDelay {
    pub fn new(rate: u32, left_frames: f64, right_frames: f64) -> Result<StereoDelay, &'static str> {
        validate_rate(rate)?;
        let left = delay_offset(left_frames, rate)?;
        let right = delay_offset(right_frames, rate)?;
        let length = left.whole.max(right.whole) + 2;
        let mut buffer = Vec::with_capacity(length);
        for _ in 0..length { buffer.push(SILENCE); }
        Ok(StereoDelay { buffer, cursor: 0, left, right })
    }

    fn push(&mut self, sample: Frame) -> Frame {
        let cursor = self.cursor;
        let length = self.buffer.len();
        self.buffer[cursor] = sample;
        self.cursor = if cursor + 1 == length { 0 } else { cursor + 1 };
        read_delay(&self.buffer, cursor, self.left, self.right)
    }

    pub fn process_frame(&mut self, sample: Frame) -> Result<Frame, &'static str> {
        if !valid_frame(sample) { return Err("delay input contains an invalid sample"); }
        Ok(self.push(sample))
    }

    pub fn process(&mut self, samples: &mut [Frame]) -> Result<(), &'static str> {
        if samples.len() > MAX_BLOCK_FRAMES { return Err("delay block exceeds frame budget"); }
        for sample in &*samples {
            if !valid_frame(*sample) { return Err("delay input contains an invalid sample"); }
        }
        for sample in samples { *sample = self.push(*sample); }
        Ok(())
    }
}


pub struct Spatializer {
    delay: StereoDelay,
    left_gain: f64,
    right_gain: f64,
}

impl Spatializer {
    // A stationary mono point source. Equal-power pan is -1 left to +1
    // right. Optional physical propagation uses 343 m/s, and the far ear
    // gets up to 0.65 ms extra delay. This is not an HRTF model.
    pub fn new(
        rate: u32, pan: f64, distance_m: f64, propagation_delay: bool,
    ) -> Result<Spatializer, &'static str> {
        validate_rate(rate)?;
        if !pan.is_finite() || pan < -1.0 || pan > 1.0 { return Err("spatial pan must be -1..1"); }
        if !distance_m.is_finite() || distance_m < 1.0 || distance_m > 300.0 {
            return Err("spatial distance must be 1..300 metres");
        }
        let distance_gain = div(1.0, distance_m);
        let angle = mul(add(pan, 1.0), 0.7853981633974483);
        let propagation = if propagation_delay { div(mul(distance_m, rate as f64), 343.0) } else { 0.0 };
        let far_delay = mul(mul(pan.abs(), 0.00065), rate as f64);
        let delay = StereoDelay::new(rate,
            if pan > 0.0 { add(propagation, far_delay) } else { propagation },
            if pan < 0.0 { add(propagation, far_delay) } else { propagation })?;
        let left_gain = if pan == 1.0 { 0.0 } else { mul(distance_gain, angle.cos()) };
        let right_gain = if pan == -1.0 { 0.0 } else { mul(distance_gain, angle.sin()) };
        Ok(Spatializer { delay, left_gain, right_gain })
    }

    pub fn process_frame(&mut self, input: f64) -> Result<Frame, &'static str> {
        if !valid_sample(input) { return Err("spatial input contains an invalid sample"); }
        Ok(self.delay.push((mul(input, self.left_gain), mul(input, self.right_gain))))
    }
}

fn compare_convolution(length: usize, mono: bool) -> Result<(), &'static str> {
    let input_frames = 561;
    let total_frames = input_frames + length - 1;
    let mut impulse = Vec::with_capacity(length);
    for tap in 0..length {
        let time = (tap as u32) as f64;
        impulse.push((
            div(mul(0.07, mul(time, 1.87).cos()), add(1.0, mul(time, 0.021))),
            div(mul(0.04, mul(time, 0.91).sin()), add(1.0, mul(time, 0.037))),
        ));
    }
    let mut uninterrupted = Vec::with_capacity(total_frames);
    let mut fragmented = Vec::with_capacity(total_frames);
    let mut input = Vec::with_capacity(total_frames);
    for index in 0..total_frames {
        let time = (index as u32) as f64;
        let value = if index < input_frames && (index < 24 || index >= 400) {
            (mul(0.31, mul(time, 0.127).sin()), mul(0.17, mul(time, 0.332).cos()))
        } else { SILENCE };
        uninterrupted.push(value);
        fragmented.push(value);
        input.push(value);
    }

    let dry = 0.3;
    let wet = 0.8;
    let mut long = Convolver::new(48000, 48000, &impulse, mono, dry, wet)?;
    let mut short = Convolver::new(48000, 48000, &impulse, mono, dry, wet)?;
    assert!(long.tail_frames() == length - 1);
    long.process(&mut uninterrupted)?;
    let mut offset = 0;
    let block_sizes = [1, 31, 65, 2, 203];
    let mut block = 0;
    while offset < total_frames {
        let end = (offset + block_sizes[block % block_sizes.len()]).min(total_frames);
        short.process(&mut fragmented[offset..end])?;
        offset = end;
        block += 1;
    }
    assert!(uninterrupted == fragmented && short.position() == total_frames);

    let tolerance = 1e-10;
    for index in 0..total_frames {
        let mut reference = SILENCE;
        for j in 0..(index + 1).min(length) {
            let coefficients = impulse[j];
            let source = input[index - j];
            reference.0 = add(reference.0, mul(source.0, coefficients.0));
            reference.1 = add(reference.1, mul(source.1, if mono { coefficients.0 } else { coefficients.1 }));
        }
        let current = input[index];
        let wanted = (add(mul(current.0, dry), mul(reference.0, wet)), add(mul(current.1, dry), mul(reference.1, wet)));
        assert!(sub(uninterrupted[index].0, wanted.0).abs() < tolerance);
        assert!(sub(uninterrupted[index].1, wanted.1).abs() < tolerance);
    }
    Ok(())
}

pub(crate) fn selftest() -> Result<(), &'static str> {
    for length in [1, 63, 64, 65, 129, 513, 1051] {
        compare_convolution(length, true)?;
        compare_convolution(length, false)?;
    }
    let impulse = [(0.5, -0.25)];
    let mut no_latency = Convolver::new(48000, 48000, &impulse, false, 0.0, 2.0)?;
    assert!(no_latency.process_frame((0.75, -0.5))? == (0.75, 0.25));
    assert!(Convolver::new(48000, 44100, &impulse, false, 0.0, 1.0).is_err());
    assert!(Convolver::new(48000, 48000, &[], true, 0.0, 1.0).is_err());
    let oversized = vec![SILENCE; MAX_IMPULSE_FRAMES + 1];
    assert!(Convolver::new(48000, 48000, &oversized, true, 0.0, 1.0).is_err());
    assert!(Convolver::new(48000, 48000, &[(f64::INFINITY, 0.0)], true, 0.0, 1.0).is_err());

    let mut delay = StereoDelay::new(48000, 1.5, 0.0)?;
    let mut frames = [(1.0, -0.3), SILENCE, SILENCE, SILENCE];
    delay.process(&mut frames)?;
    assert!(frames == [(0.0, -0.3), (0.5, 0.0), (0.5, 0.0), SILENCE]);
    assert!(StereoDelay::new(48000, 96001.0, 0.0).is_err());
    let mut centre = Spatializer::new(48000, 0.0, 2.0, false)?;
    let (left, right) = centre.process_frame(1.0)?;
    assert!(sub(left,right).abs() < 1e-14 && sub(add(mul(left,left),mul(right,right)),0.25).abs() < 1e-14);
    let mut position = Spatializer::new(48000, 0.5, 1.0, false)?;
    let (first_left, first_right) = position.process_frame(1.0)?;
    assert!(first_left == 0.0 && sub(first_right, 0.9238795325112867).abs() < 1e-12);
    let mut early = SILENCE;
    for _ in 0..14 { early = position.process_frame(0.0)?; }
    assert!(early == SILENCE);
    let (part1, _) = position.process_frame(0.0)?;
    let (part2, _) = position.process_frame(0.0)?;
    assert!(sub(add(part1, part2), 0.3826834323650898).abs() < 1e-12);
    assert!(Spatializer::new(48000, 0.0, 0.0, false).is_err());
    Ok(())
}
