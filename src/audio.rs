// A sample-clock mixer. Source and export PCM are i16; filters and the
// accumulator keep 20 fractional bits in signed PCM units until export.

pub const MAX_FRAMES: usize = 28_800_000;
pub const MAX_LAYERS: usize = 128;
// Short notes can be much more numerous than source clips. Keep a separate
// overall cap without increasing any source, filter or decoded-byte budget.
pub(crate) const MAX_EVENTS: usize = 512;
pub(crate) const PCM_UNIT: i64 = 1_048_576;
// IEEE float is accepted up to eight times normalized full scale. The FIR
// can amplify that by at most eight, and the layer gain by at most four.
pub(crate) const FULL_SCALE_Q20: i64 = 32768 * PCM_UNIT;

const GAIN_UNIT: i64 = 1_000_000;


pub struct Audio {
    pub sample_rate: u32,
    pub channels: u16,
    pub samples: Vec<i16>,
}

// Signed normalized Q20 PCM16-units at the common DSP boundary. PCM16
// sources can opt into exact, smaller native samples for FIR convolution.
pub(crate) trait SampleSource {
    fn rate(&self) -> u32;
    fn channels(&self) -> u16;
    fn sample_count(&self) -> usize;
    fn sample_q20(&self, index: usize) -> i64;
    fn pcm16(&self) -> Option<&[i16]>;
}

impl SampleSource for Audio {
    fn rate(&self) -> u32 { self.sample_rate }
    fn channels(&self) -> u16 { self.channels }
    fn sample_count(&self) -> usize { self.samples.len() }
    fn sample_q20(&self, index: usize) -> i64 { self.samples[index] as i64 * PCM_UNIT }
    fn pcm16(&self) -> Option<&[i16]> { Some(self.samples.as_slice()) }
}


pub struct Mix {
    pub sample_rate: u32,
    // Sources after filtering are bounded by 64 × 32768 PCM; 512 events
    // at 4× gain use at most 2^52 units per channel. Never saturate this buffer.
    frames: Vec<(i64, i64)>,
    layers: usize,
}

pub(crate) struct Placement<'a> {
    pub start: usize,
    pub gain: i64,
    pub pan: i64,
    pub fade_in: usize,
    pub fade_out: usize,
    pub amp: Option<&'a crate::note_amp::Prepared<crate::effects::Automation>>,
}

pub struct Stats {
    pub frames: usize,
    pub peak: u64,
    pub clipped_samples: usize,
    pub sum_squares: u64,
}

#[derive(Clone, Copy)]
pub(crate) enum OutputChannels { Mono, Stereo }

impl OutputChannels {
    pub(crate) fn from_count(count: usize) -> Result<Self, &'static str> {
        match count {
            1 => Ok(Self::Mono),
            2 => Ok(Self::Stereo),
            _ => Err("channels must be 1 (mono) or 2 (stereo)"),
        }
    }
    pub(crate) fn count(&self) -> u16 {
        match self { Self::Mono => 1, Self::Stereo => 2 }
    }
}

pub fn mixer(sample_rate: u32, frames: usize) -> Result<Mix, &'static str> {
    if sample_rate < 8000 || sample_rate > 96000 || frames == 0 || frames > MAX_FRAMES {
        return Err("unsupported sample rate or duration");
    }
    let mut output: Vec<(i64, i64)> = Vec::with_capacity(frames);
    for _ in 0..frames {
        output.push((0, 0));
    }
    Ok(Mix { sample_rate, frames: output, layers: 0 })
}

pub(crate) fn pcm_frames(source: &impl SampleSource) -> Result<usize, &'static str> {
    let channels = source.channels() as usize;
    if channels != 1 && channels != 2 {
        return Err("only mono and stereo are supported");
    }
    if source.sample_count() % channels != 0 {
        return Err("source contains a partial frame");
    }
    let frames = source.sample_count() / channels;
    if frames > MAX_FRAMES {
        return Err("source exceeds frame limit");
    }
    Ok(frames)
}

pub(crate) fn check_range(source: &impl SampleSource, first: usize, count: usize) -> Result<(), &'static str> {
    let frames = pcm_frames(source)?;
    if first > frames || count > frames - first {
        return Err("source range exceeds clip duration");
    }
    Ok(())
}

// Nearest integer with ties away from zero. All denominators are positive.
pub(crate) fn rounded_ratio(value: i64, divisor: i64) -> i64 {
    let half=divisor/2;
    let biased=if value>=0{value.checked_add(half)}else{value.checked_sub(half)};
    if let Some(biased)=biased{return biased/divisor;}
    // Same signed nearest result without stretching the signed numerator.
    // Overflow here implies divisor >= 2, so the quotient +/- 1 still fits.
    let whole=value/divisor;
    let rem=value%divisor;
    let threshold=divisor-half;
    if rem>=threshold{whole+1}else if rem<=-threshold{whole-1}else{whole}
}

fn gain_sample(sample: i64, gain: i64) -> i64 {
    // 64 × 32768 × 2^20 source units × 4,000,000 < i64::MAX.
    if gain == GAIN_UNIT { sample } else if gain == -GAIN_UNIT { -sample } else { rounded_ratio(sample * gain, GAIN_UNIT) }
}

fn fade_sample(sample: i64, position: i64, length: i64) -> i64 {
    // Split before multiplying: the full sample × position could overflow
    // on a long fade; the remainder product is bounded by MAX_FRAMES².
    let whole = sample / length;
    let remainder = sample % length;
    whole * position + rounded_ratio(remainder * position, length)
}

// Linear balance: center preserves both channels; extremes mute one side.
// The original symmetric fade is in output frames, with zero at both ends.
pub fn layer(
    mix: &mut Mix, source: &Audio, start: usize, gain: i64, pan: i64, fade: usize,
) -> Result<(), &'static str> {
    let count = pcm_frames(source)?;
    let placement = Placement { start, gain, pan, fade_in: fade, fade_out: fade, amp: None };
    layer_range(mix, source, 0, count, &placement)
}

pub(crate) fn layer_range(
    mix: &mut Mix, source: &impl SampleSource, first: usize, count: usize, placement: &Placement,
) -> Result<(), &'static str> {
    layer_range_checked(mix, source, first, count, placement, &|| Ok(()))
}

pub(crate) fn layer_range_checked(
    mix: &mut Mix, source: &impl SampleSource, first: usize, count: usize, placement: &Placement,
    check: &impl Fn() -> Result<(), &'static str>,
) -> Result<(), &'static str> {
    if source.rate() != mix.sample_rate {
        return Err("sample-rate mismatch; set resample to convert the source");
    }
    check_range(source, first, count)?;
    let channels = source.channels() as usize;
    layer_from_checked(mix, count, placement, check, |frame| {
        let index = (first + frame) * channels;
        let left = source.sample_q20(index);
        let right = if channels == 1 { left } else { source.sample_q20(index + 1) };
        (left, right)
    })
}

// The frame provider is called once per output frame, in increasing order.
// Internal providers must stay within ±64 × 32768 PCM units.
pub(crate) fn layer_from(
    mix: &mut Mix, count: usize, placement: &Placement, sample_at: impl FnMut(usize) -> (i64, i64),
) -> Result<(), &'static str> {
    layer_from_checked(mix, count, placement, &|| Ok(()), sample_at)
}

pub(crate) fn layer_from_checked(
    mix: &mut Mix, count: usize, placement: &Placement, check: &impl Fn() -> Result<(), &'static str>,
    sample_at: impl FnMut(usize) -> (i64, i64),
) -> Result<(), &'static str> {
    layer_window_from(mix, count, 0, count, placement, check, sample_at)
}

// `placement.start` is local to this output block; `cursor` is the
// authored position in the original play. Never restart fades at block edges.
pub(crate) fn layer_window_from(
    mix: &mut Mix, play_frames: usize, cursor: usize, count: usize, placement: &Placement,
    check: &impl Fn() -> Result<(), &'static str>, mut sample_at: impl FnMut(usize) -> (i64, i64),
) -> Result<(), &'static str> {
    if cursor > play_frames || count > play_frames - cursor { return Err("invalid sound block"); }
    let start = placement.start;
    let gain = placement.gain;
    let pan = placement.pan;
    if gain < -4000 || gain > 4000 || pan < -1000 || pan > 1000 {
        return Err("gain must be -4000..4000 and pan -1000..1000");
    }
    if mix.layers >= MAX_EVENTS {
        return Err("too many layers");
    }
    if start >= mix.frames.len() || count > mix.frames.len() - start {
        return Err("layer does not fit mix duration");
    }
    let fade_in = placement.fade_in;
    let fade_out = placement.fade_out;
    if fade_in > play_frames || fade_out > play_frames - fade_in {
        return Err("fade length exceeds layer duration");
    }
    let left_gain = gain * if pan > 0 { 1000 - pan } else { 1000 };
    let right_gain = gain * if pan < 0 { 1000 + pan } else { 1000 };
    let fade_out_start = play_frames - fade_out;
    let mut amp = placement.amp.map(|amp| (amp, amp.sampler.reader(amp.gain_clock(cursor))));
    for frame in 0..count {
        if frame & 255 == 0 { check()?; }
        let play_at = cursor + frame;
        let (left, right) = sample_at(play_at);
        let mut left = gain_sample(left, left_gain);
        let mut right = gain_sample(right, right_gain);
        if play_at < fade_in {
            left = fade_sample(left, play_at as i64, fade_in as i64);
            right = fade_sample(right, play_at as i64, fade_in as i64);
        } else if play_at >= fade_out_start {
            let remaining = (play_frames - play_at - 1) as i64;
            left = fade_sample(left, remaining, fade_out as i64);
            right = fade_sample(right, remaining, fade_out as i64);
        }
        if let Some((amp, shape)) = &mut amp {
            let scale = shape.gain(amp.gain_clock(play_at));
            if scale != 1.0 {
                use crate::effects::{self, fmul};
                left = effects::channel_output(fmul(effects::channel_input(left), scale))?;
                right = effects::channel_output(fmul(effects::channel_input(right), scale))?;
            }
        }
        let out = &mut mix.frames[start + frame];
        out.0 += left;
        out.1 += right;
    }
    mix.layers += 1;
    Ok(())
}

pub(crate) fn mix_frames(mix: &Mix) -> &[(i64, i64)] { &mix.frames }
pub(crate) fn mix_frames_mut(mix: &mut Mix) -> &mut [(i64, i64)] { &mut mix.frames }

// Routing an owned buffer does not count as adding an authored layer.
pub(crate) fn reset_mix_layers(mix: &mut Mix) { mix.layers = 0; }

// A contiguous continuation of the previous layer does not consume a
// second authored voice. Only use after a successful preceding segment.
pub(crate) fn resume_mix_layer(mix: &mut Mix) -> Result<(), &'static str> {
    if mix.layers == 0 { return Err("missing preceding layer segment"); }
    mix.layers -= 1;
    Ok(())
}

pub fn inspect(audio: &Audio) -> Stats {
    let mut stats = Stats { frames: audio.samples.len() / audio.channels as usize, peak: 0, clipped_samples: 0, sum_squares: 0 };
    for sample in &audio.samples {
        let value = *sample as i64;
        let magnitude = value.unsigned_abs();
        if magnitude > stats.peak { stats.peak = magnitude; }
        if value == 32767 || value == -32768 { stats.clipped_samples += 1; }
        stats.sum_squares += magnitude * magnitude;
    }
    stats
}

// Pass an exact numerator and a binary denominator through to the encoder.
// A mono midpoint can fall between Q20 codes; rounding it here as well as
// at export would change ties. Mixing/effects always stay stereo.
#[inline(always)]
pub(crate) fn export_samples(
    frames:&[(i64,i64)],channels:OutputChannels,mut sample:impl FnMut(i64,u32),
)->Result<(),&'static str>{
    match channels {
        OutputChannels::Stereo=>{
            for &(left,right) in frames{sample(left,0);sample(right,0);}
        }
        OutputChannels::Mono=>{
            // Routed taps guarantee representability per channel, not for their sum.
            for &(left,right) in frames{
                let numerator=left.checked_add(right).ok_or("mono export exceeded mixer headroom")?;
                sample(numerator,1);
            }
        }
    }
    Ok(())
}

pub(crate) fn finish_channels(mix:&Mix,channels:OutputChannels)->Result<(Audio,Stats),&'static str>{
    let mut output: Vec<i16> = Vec::with_capacity(mix.frames.len() * channels.count() as usize);
    let mut stats = Stats { frames: mix.frames.len(), peak: 0, clipped_samples: 0, sum_squares: 0 };
    export_samples(&mix.frames,channels,|value,shift|{
        let sample = rounded_ratio(value, PCM_UNIT << shift);
        // Report the rounded pre-clamp peak in integer PCM units; count
        // only samples whose quantized value required PCM16 saturation.
        let magnitude = sample.unsigned_abs();
        if magnitude > stats.peak { stats.peak = magnitude; }
        let limited = if sample > 32767 {
            stats.clipped_samples += 1;
            32767
        } else if sample < -32768 {
            stats.clipped_samples += 1;
            -32768
        } else { sample };
        let absolute = limited.unsigned_abs();
        stats.sum_squares += absolute * absolute;
        output.push(limited as i16);
    })?;
    Ok((Audio { sample_rate: mix.sample_rate, channels: channels.count(), samples: output }, stats))
}

pub fn finish(mix:&Mix)->Result<(Audio,Stats),&'static str>{
    finish_channels(mix, OutputChannels::Stereo)
}

pub(crate) fn selftest_fidelity() -> Result<(), &'static str> {
    // Pure arithmetic, no recipe or output. Wide reference is independent of
    // the fast-path bias and handles the signed endpoints exactly.
    for divisor in [1i64,2,3,4,7,127,4096,8192,PCM_UNIT,i64::MAX] {
        let bias=i128::from(divisor/2);
        for value in [i64::MIN,i64::MIN+1,-8,-7,-4,-3,-2,-1,0,1,2,3,4,7,8,i64::MAX-1,i64::MAX] {
            let signed=i128::from(value);
            let exact=(if value<0{signed-bias}else{signed+bias})/i128::from(divisor);
            assert_eq!(i128::from(rounded_ratio(value,divisor)),exact);
        }
    }
    let mut observed=Vec::new();
    export_samples(&[(i64::MAX,-i64::MAX),(2,1),(-2,-1)],OutputChannels::Mono,
        |sample,shift|observed.push((sample,shift)))?;
    assert_eq!(observed,[(0,1),(3,1),(-3,1)]);
    for frame in [(i64::MAX,1),(i64::MIN,-1)] {
        assert_eq!(export_samples(&[frame],OutputChannels::Mono,|_,_|unreachable!()),
            Err("mono export exceeded mixer headroom"));
    }
    let low = Audio { sample_rate: 48000, channels: 1, samples: vec![1, -1] };
    let mut mix = mixer(48000, 2)?;
    layer(&mut mix, &low, 0, 500, 0, 0)?;
    layer(&mut mix, &low, 0, 500, 0, 0)?;
    let (result, stats) = finish(&mix)?;
    assert!(result.samples[0] == 1 && result.samples[1] == 1);
    assert!(result.samples[2] == -1 && result.samples[3] == -1);
    assert!(stats.peak == 1 && stats.clipped_samples == 0 && stats.sum_squares == 4);

    // Exact inversion and cancellation before clamping, including the asymmetric PCM16 rail.
    let rail = Audio { sample_rate: 48000, channels: 1, samples: vec![-32768, 32767, 1, -1] };
    let mut inverted = mixer(48000, 4)?;
    layer(&mut inverted, &rail, 0, -1000, 0, 0)?;
    let (result, stats) = finish(&inverted)?;
    assert!(result.samples[0] == 32767 && result.samples[2] == -32767);
    assert!(stats.peak == 32768 && stats.clipped_samples == 2);
    layer(&mut inverted, &rail, 0, 1000, 0, 0)?;
    let (_, stats) = finish(&inverted)?;
    assert!(stats.peak == 0 && stats.clipped_samples == 0);
    assert!(layer(&mut inverted, &rail, 0, -4001, 0, 0).is_err());

    // Prove both all-positive overload and late cancellation at the largest
    // permitted source magnitude, layer count and gain, without huge fixtures.
    let maximum = 64 * FULL_SCALE_Q20;
    let placement = Placement { start: 0, gain: 4000, pan: 0, fade_in: 0, fade_out: 0, amp: None };
    let mut overloaded = mixer(48000, 1)?;
    let mut cancelled = mixer(48000, 1)?;
    for i in 0..MAX_EVENTS {
        layer_from(&mut overloaded, 1, &placement, |_| (maximum, -maximum))?;
        let signed = if i < MAX_EVENTS / 2 { maximum } else { -maximum };
        layer_from(&mut cancelled, 1, &placement, |_| (signed, -signed))?;
    }
    let (peaks, clipped) = finish(&overloaded)?;
    assert!(peaks.samples[0] == 32767 && peaks.samples[1] == -32768);
    assert!(clipped.peak == 4_294_967_296 && clipped.clipped_samples == 2);
    let (mono, mono_stats) = finish_channels(&overloaded, OutputChannels::Mono)?;
    assert!(mono.channels == 1 && mono.samples[0] == 0 && mono_stats.clipped_samples == 0);
    let mut half = mixer(48000, 1)?;
    mix_frames_mut(&mut half)[0] = (PCM_UNIT - 1, 0);
    let (mono, _) = finish_channels(&half, OutputChannels::Mono)?;
    assert!(mono.samples[0] == 0);
    mix_frames_mut(&mut half)[0] = (PCM_UNIT, 0);
    let (mono, _) = finish_channels(&half, OutputChannels::Mono)?;
    assert!(mono.samples[0] == 1);
    let (zero, silent) = finish(&cancelled)?;
    assert!(zero.samples[0] == 0 && zero.samples[1] == 0);
    assert!(silent.peak == 0 && silent.clipped_samples == 0);
    assert!(layer_from(&mut cancelled, 1, &placement, |_| (0, 0)).is_err());
    let fade_length = MAX_FRAMES as i64;
    let max_gain_sample = maximum * 4;
    assert!(fade_sample(max_gain_sample, fade_length / 2, fade_length) == max_gain_sample / 2);
    assert!(fade_sample(-max_gain_sample, fade_length / 2, fade_length) == -max_gain_sample / 2);
    Ok(())
}
