// Offline sample-rate conversion for recorded PCM. Build the band-limited
// polyphase bank once per rate pair, then use integer convolution and a rational
// source clock. No allocation, trigonometry or floating point per sample.
use crate::audio::{self, Audio, Mix, Placement, SampleSource, MAX_FRAMES, PCM_UNIT};

use crate::pitch;

const Q: i64 = PCM_UNIT;
const PI: f64 = 3.141592653589793;
const MAX_PHASES: i64 = 256;
const MAX_KERNEL_L1: u64 = 8 * Q as u64;

fn fadd(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) + (b)).to_bits())
}
fn fsub(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) - (b)).to_bits())
}
fn fmul(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) * (b)).to_bits())
}
fn fdiv(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) / (b)).to_bits())
}
fn real(i: i64) -> f64 {
    // All callers pass bounded sample rates, table indices, or Q.
    if i < -2_147_483_648 || i > 2_147_483_647 { panic!("resampling integer exceeds exact conversion range"); }
    (i as i32) as f64
}
fn coeff(x: f64) -> i64 { x.round() as i64 }

fn gcd(mut a: i64, mut b: i64) -> i64 {
    while b > 0 {
        let rest = a % b;
        a = b;
        b = rest;
    }
    a
}

fn kernel(offset: f64, cutoff: f64, radius: i64) -> f64 {
    let d = fdiv(offset, real(radius));
    if d.abs() >= 1.0 { return 0.0; }
    let r = fmul(PI, d);
    let window = fadd(0.42, fadd(fmul(0.5, r.cos()), fmul(0.08, fmul(2.0, r).cos())));
    let x = fmul(PI, fmul(cutoff, offset));
    let sinc = if x.abs() < 1e-12 { 1.0 } else { fdiv(x.sin(), x) };
    fmul(cutoff, fmul(window, sinc))
}

fn bank(phases: i64, cutoff: f64, radius: i64) -> Result<Vec<Vec<i64>>, &'static str> {
    // The extra phase represents exactly source frame base + 1 for arbitrary
    // fractional rates rounded to the nearest phase.
    let mut output: Vec<Vec<i64>> = Vec::with_capacity((phases + 1) as usize);
    for p in 0..phases + 1 {
        let fractional = fdiv(real(p), real(phases));
        let mut raw: Vec<f64> = Vec::with_capacity((2 * radius + 1) as usize);
        let mut total = 0.0;
        for j in -radius..radius + 1 {
            let value = kernel(fsub(real(j), fractional), cutoff, radius);
            total = fadd(total, value);
            raw.push(value);
        }
        if !total.is_finite() || total < 0.5 || total > 1.5 {
            return Err("invalid resampling kernel");
        }
        let mut weights: Vec<i64> = Vec::with_capacity(raw.len());
        let mut sum = 0;
        for value in &raw {
            let w = coeff(fmul(fdiv(*value, total), real(Q)));
            // Bound the DC adjustment even before checking the final bank.
            if w < -2 * Q || w > 2 * Q { return Err("invalid resampling coefficient"); }
            weights.push(w);
            sum += w;
        }
        // Preserve DC exactly after quantization, adjusting the nearest tap.
        let center = radius + if p * 2 >= phases { 1 } else { 0 };
        *weights.get_mut(center as usize).ok_or("invalid resampling center")? += Q - sum;
        // The corrected phase can never yield more than 8 × full-scale PCM.
        // Check the sum of magnitudes, not just the DC-normalized sum.
        let mut magnitude = 0;
        for weight in &weights {
            magnitude += weight.unsigned_abs();
        }
        if magnitude > MAX_KERNEL_L1 { return Err("resampling kernel exceeds headroom"); }
        output.push(weights);
    }
    Ok(output)
}

pub fn output_frames(source: &Audio, out_rate: u32) -> Result<usize, &'static str> {
    let frames = audio::pcm_frames(source)?;
    range_output_frames(source, 0, frames, out_rate)
}

pub(crate) fn range_output_frames(
    source: &impl SampleSource, first: usize, count: usize, out_rate: u32,
) -> Result<usize, &'static str> {
    audio::check_range(source, first, count)?;
    convert_count(count, source.rate(), out_rate)
}

pub(crate) fn convert_count(count: usize, input: u32, output: u32) -> Result<usize, &'static str> {
    if count > MAX_FRAMES { return Err("source exceeds frame limit"); }
    if !(8000..=96000).contains(&input) || !(8000..=96000).contains(&output) {
        return Err("invalid PCM for resampling");
    }
    convert_clock_count(count,input as u64,output as u64)
}

// Shared first output grid at or after a source-frame boundary. The clock
// units must match; bent note starts keep their existing Q16 precision.
pub(crate) fn convert_clock_count(count:usize,input:u64,output:u64)->Result<usize,&'static str>{
    if count>MAX_FRAMES {return Err("source exceeds frame limit");}
    if input==0 || output==0 {return Err("invalid PCM for resampling");}
    let span=(count as u64).checked_mul(output).ok_or("resampled clip exceeds frame limit")?;
    let frames=span/input+u64::from(span%input!=0);
    if frames>MAX_FRAMES as u64 {return Err("resampled clip exceeds frame limit");}
    Ok(frames as usize)
}

pub fn layer(
    mix: &mut Mix, source: &Audio, start: usize, gain: i64, pan: i64, fade: usize,
) -> Result<(), &'static str> {
    let frames = audio::pcm_frames(source)?;
    let placement = Placement { start, gain, pan, fade_in: fade, fade_out: fade, amp: None };
    layer_range(mix, source, 0, frames, &placement)
}

pub(crate) fn layer_range(
    mix: &mut Mix, source: &impl SampleSource, first: usize, count: usize, placement: &Placement,
) -> Result<(), &'static str> {
    let out_rate = mix.sample_rate;
    if source.rate() == out_rate || count == 0 {
        range_output_frames(source, first, count, out_rate)?;
        if count == 0 { return audio::layer_from(mix, 0, placement, |_| (0, 0)); }
        return audio::layer_range(mix, source, first, count, placement);
    }
    let filter = prepare(source.rate(), out_rate)?;
    let frames = convert_count(count, source.rate(), out_rate)?;
    layer_prepared(mix, source, first, count, placement, &filter, frames, |_| {})
}


pub(crate) struct Filter {
    input: u32,
    output: u32,
    phases: i64,
    dynamic: bool,
    radius: i64,
    windows: Vec<Vec<i64>>,
}

impl Filter {
    // Supply both FIR wings, including source beyond a gate. Cursor is
    // measured from the original play, never from the current mix block.
    pub(crate) fn footprint(&self, cursor: usize, frames: usize, total: usize) -> (usize, usize) {
        let a = cursor * self.input as usize / self.output as usize;
        let b = (cursor + frames - 1) * self.input as usize / self.output as usize;
        let begin = a.saturating_sub(self.radius as usize);
        let end = total.min(b + self.radius as usize + 1);
        (begin, end - begin)
    }

    pub(crate) fn footprint_bend(&self, clock: &pitch::Clock, cursor: usize, frames: usize, total: usize) -> (usize, usize) {
        let a = clock.sample(cursor, self.output);
        let b = clock.sample(cursor + frames - 1, self.output);
        let begin = a.saturating_sub(self.radius as usize);
        let end = total.min(b + self.radius as usize + 1);
        (begin, end - begin)
    }

    pub(crate) fn matches(&self, input: u32, output: u32) -> bool {
        self.matches_mode(input, output, false)
    }

    pub(crate) fn matches_mode(&self, input: u32, output: u32, dynamic: bool) -> bool {
        self.input == input && self.output == output && self.dynamic == dynamic
    }
}

pub(crate) fn prepare(input: u32, output: u32) -> Result<Filter, &'static str> {
    prepare_mode(input, output, false)
}

pub(crate) fn prepare_mode(input: u32, output: u32, dynamic: bool) -> Result<Filter, &'static str> {
    if input < 8000 || input > 96000 || output < 8000 || output > 96000 {
        return Err("invalid PCM for resampling");
    }
    let in_rate = input as i64;
    let out_hz = output as i64;
    let divisor = gcd(in_rate, out_hz);
    let phase_exact = out_hz / divisor;
    let phases = if !dynamic && phase_exact <= MAX_PHASES { phase_exact } else { MAX_PHASES };
    let ratio = fdiv(real(out_hz), real(in_rate));
    let cutoff = fmul(0.94, if ratio < 1.0 { ratio } else { 1.0 });
    let radius = coeff(fdiv(16.0, cutoff).ceil());
    if radius < 1 || radius > 205 { return Err("invalid resampling radius"); }
    let windows = bank(phases, cutoff, radius)?;
    Ok(Filter { input, output, phases, dynamic, radius, windows })
}

// A caller may retain raw frames while the first play is mixed. Observation
// is before placement, gain, pan, envelopes, summing and final PCM16 rounding.
pub(crate) fn layer_prepared(
    mix: &mut Mix, source: &impl SampleSource, first: usize, count: usize, placement: &Placement,
    filter: &Filter, out_frames: usize, observe: impl FnMut((i64, i64)),
) -> Result<(), &'static str> {
    layer_prepared_checked(mix, source, first, count, placement, filter, out_frames, &|| Ok(()), observe)
}

pub(crate) fn layer_prepared_checked(
    mix: &mut Mix, source: &impl SampleSource, first: usize, count: usize, placement: &Placement,
    filter: &Filter, out_frames: usize, check: &impl Fn() -> Result<(), &'static str>, observe: impl FnMut((i64, i64)),
) -> Result<(), &'static str> {
    layer_window(mix, source, first, count, placement, filter, out_frames, 0, out_frames, check, observe)
}

pub(crate) fn layer_window(
    mix: &mut Mix, source: &impl SampleSource, first: usize, count: usize, placement: &Placement,
    filter: &Filter, out_frames: usize, cursor: usize, take: usize,
    check: &impl Fn() -> Result<(), &'static str>, observe: impl FnMut((i64, i64)),
) -> Result<(), &'static str> {
    if !filter.matches(source.rate(), mix.sample_rate) || count == 0 || source.rate() == mix.sample_rate {
        return Err("invalid prepared conversion");
    }
    // Truncate after conversion, keeping the real samples on both sides
    // of the last requested output frame for the interpolation filter.
    if out_frames > range_output_frames(source, first, count, mix.sample_rate)? {
        return Err("requested playback exceeds source duration");
    }
    segment(mix, source, 0, first, count, placement, filter, out_frames, cursor, take, check, observe)
}

pub(crate) fn segment(
    mix: &mut Mix, source: &impl SampleSource, origin: usize, first: usize, count: usize, placement: &Placement,
    filter: &Filter, out_frames: usize, cursor: usize, take: usize,
    check: &impl Fn() -> Result<(), &'static str>, observe: impl FnMut((i64, i64)),
) -> Result<(), &'static str> {
    if cursor > out_frames || take > out_frames - cursor || filter.output != mix.sample_rate {
        return Err("invalid resampling window");
    }
    if take > 0 {
        let (offset, len) = filter.footprint(cursor, take, count);
        if first + offset < origin { return Err("missing resampler history"); }
        audio::check_range(source, first + offset - origin, len)?;
    }
    let channels = source.channels() as usize;
    let skip = channels * origin;
    // Select the sample representation once, not on every FIR tap. PCM16
    // products already yield Q20, while wide products yield Q40.
    if let Some(samples) = source.pcm16() {
        layer_filtered(mix, first, count, channels, out_frames, cursor, take, placement, filter,
            |i| samples[i - skip] as i64, false, check, observe)
    } else {
        layer_filtered(mix, first, count, channels, out_frames, cursor, take, placement, filter,
            |i| source.sample_q20(i - skip), true, check, observe)
    }
}

pub(crate) fn segment_bend(
    mix: &mut Mix, source: &impl SampleSource, origin: usize, first: usize, count: usize,
    placement: &Placement, filter: &Filter, clock: &pitch::Clock, out_frames: usize,
    cursor: usize, take: usize, check: &impl Fn() -> Result<(), &'static str>,
) -> Result<(), &'static str> {
    if cursor > out_frames || take > out_frames - cursor || !filter.matches_mode(clock.max_rate, mix.sample_rate, true) {
        return Err("invalid bend resampler window");
    }
    if take > 0 {
        let (offset, len) = filter.footprint_bend(clock, cursor, take, count);
        if first + offset < origin { return Err("missing bend resampler history"); }
        audio::check_range(source, first + offset - origin, len)?;
    }
    let channels = source.channels() as usize;
    let skip = channels * origin;
    let position = clock.phase_provider(cursor, mix.sample_rate);
    if let Some(samples) = source.pcm16() {
        layer_with_clock(mix, first, count, channels, out_frames, cursor, take, placement, filter,
            |i| samples[i - skip] as i64, false, check, position, |_| {})
    } else {
        layer_with_clock(mix, first, count, channels, out_frames, cursor, take, placement, filter,
            |i| source.sample_q20(i - skip), true, check, position, |_| {})
    }
}

fn layer_filtered(
    mix: &mut Mix, first: usize, count: usize, channels: usize, out_frames: usize, cursor: usize, take: usize,
    placement: &Placement, filter: &Filter, sample: impl Fn(usize) -> i64,
    wide: bool, check: &impl Fn() -> Result<(), &'static str>, observe: impl FnMut((i64, i64)),
) -> Result<(), &'static str> {
    let in_rate = filter.input as i64;
    let out_hz = filter.output as i64;
    let clock = cursor as i64 * in_rate;
    let mut base = clock / out_hz;
    let mut remainder = clock % out_hz;
    layer_with_clock(mix, first, count, channels, out_frames, cursor, take, placement, filter,
        sample, wide, check, |_| {
            let position = (base, remainder, out_hz);
            remainder += in_rate;
            base += remainder / out_hz;
            remainder %= out_hz;
            position
        }, observe)
}

// One FIR for constant and expressive playback. Only the absolute source
// clock differs; taps, phase-bank quantization and sample arithmetic do not.
fn layer_with_clock(
    mix: &mut Mix, first: usize, count: usize, channels: usize, out_frames: usize, cursor: usize, take: usize,
    placement: &Placement, filter: &Filter, sample: impl Fn(usize) -> i64, wide: bool,
    check: &impl Fn() -> Result<(), &'static str>,
    mut position: impl FnMut(usize) -> (i64, i64, i64), mut observe: impl FnMut((i64, i64)),
) -> Result<(), &'static str> {
    audio::layer_window_from(mix, out_frames, cursor, take, placement, check, |at| {
        let phase=position(at);
        let frame=filtered_frame(filter,first,count,channels,phase,&sample,wide);
        observe(frame);
        frame
    })
}

// One tap/phase calculation shared by existing playback and grain windows.
fn filtered_frame(filter:&Filter,first:usize,count:usize,channels:usize,
    position:(i64,i64,i64),sample:&impl Fn(usize)->i64,wide:bool)->(i64,i64) {
    let frames=count as i64;
    let (base,remainder,divisor)=position;
    let phase = (remainder * filter.phases + divisor / 2) / divisor;
    let weights = &filter.windows[phase as usize];
    let mut next = base - filter.radius;
    let mut left = 0;
    let mut right = 0;
    for weight in weights {
        let clamped = if next < 0 { 0 } else if next >= frames { frames - 1 } else { next };
        let index = (first + clamped as usize) * channels;
        left += sample(index) * *weight;
        if channels == 2 { right += sample(index + 1) * *weight; }
        next += 1;
    }
    // Wide path bound: 8× input headroom × 8× FIR L1 × 2^35 × 2^20.
    if wide {
        left = audio::rounded_ratio(left, Q);
        right = audio::rounded_ratio(right, Q);
    }
    (left, if channels == 1 { left } else { right })
}

impl Filter {
    pub(crate) fn tap_radius(&self)->usize {self.radius as usize}
    pub(crate) fn mono_frame(&self,source:&impl SampleSource,position:(i64,i64,i64))->i64{
        if let Some(samples)=source.pcm16() {
            filtered_frame(self,0,source.sample_count(),1,position,&|i|samples[i] as i64,false).0
        } else {
            filtered_frame(self,0,source.sample_count(),1,position,&|i|source.sample_q20(i),true).0
        }
    }
}

pub fn selftest() -> Result<(), &'static str> {
    audio::selftest_fidelity()?;
    let mut input = Vec::new();
    for _ in 0..147 { input.push(-12345); input.push(23456); }
    let stereo = Audio { sample_rate: 44100, channels: 2, samples: input };
    assert!(output_frames(&stereo, 48000)? == 160);
    let mut mix = audio::mixer(48000, 160)?;
    layer(&mut mix, &stereo, 0, 1000, 0, 0)?;
    let (changed, stats) = audio::finish(&mix)?;
    assert!(changed.samples.len() == 320 && changed.channels == 2 && changed.sample_rate == 48000);
    assert!(stats.peak == 23456 && stats.clipped_samples == 0);
    for (i, s) in changed.samples.iter().enumerate() {
        assert!(*s == if i % 2 == 0 { -12345 } else { 23456 });
    }

    let empty = Audio { sample_rate: 96000, channels: 1, samples: Vec::new() };
    let mut mix = audio::mixer(8000, 1)?;
    assert!(output_frames(&empty, 8000)? == 0);
    layer(&mut mix, &empty, 0, 1000, 0, 0)?;
    let (silence, _) = audio::finish(&mix)?;
    assert!(silence.samples[0] == 0 && silence.samples[1] == 0);

    let exact = Audio { sample_rate: 48000, channels: 1, samples: vec![-32768, 0, 32767] };
    let mut mix = audio::mixer(48000, 3)?;
    layer(&mut mix, &exact, 0, 1000, 0, 0)?;
    let (unchanged, stats) = audio::finish(&mix)?;
    assert!(unchanged.samples.len() == 6 && unchanged.samples[0] == -32768 && unchanged.samples[4] == 32767);
    assert!(stats.clipped_samples == 0);

    let mut step = Vec::new();
    for _ in 0..40 { step.push(-32767); }
    for _ in 0..40 { step.push(32767); }
    let source = Audio { sample_rate: 24000, channels: 1, samples: step };
    let mut hot = audio::mixer(48000, 160)?;
    layer(&mut hot, &source, 0, 1000, 0, 0)?;
    let (_, hot_stats) = audio::finish(&hot)?;
    assert!(hot_stats.peak > 36000 && hot_stats.clipped_samples > 0);

    let mut attenuated = audio::mixer(48000, 160)?;
    layer(&mut attenuated, &source, 0, 500, 0, 0)?;
    let (_, quiet_stats) = audio::finish(&attenuated)?;
    assert!(quiet_stats.peak > 18000 && quiet_stats.clipped_samples == 0);
    let scaled_peak = 2 * quiet_stats.peak;
    assert!(scaled_peak + 1 >= hot_stats.peak && scaled_peak <= hot_stats.peak + 1);

    let placement = Placement { start: 1, gain: 1000, pan: 0, fade_in: 0, fade_out: 0, amp: None };
    let mut range = audio::mixer(48000, 10)?;
    // Crop entirely on one side of the discontinuity. The FIR must not pull
    // opposing samples from outside the requested source range.
    assert!(range_output_frames(&source, 40, 4, 48000)? == 8);
    layer_range(&mut range, &source, 40, 4, &placement)?;
    let (cropped, _) = audio::finish(&range)?;
    assert!(cropped.samples[0] == 0 && cropped.samples[18] == 0);
    for sample in &cropped.samples[2..18] { assert!(*sample == 32767); }
    Ok(())
}
