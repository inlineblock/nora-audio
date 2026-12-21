// Wide WAV interchange for the shared signed Q20 mixer. Formats are decoded
// to the engine's PCM scale before gain, timeline, resampling, or effects.
use crate::{audio, wave};
use crate::audio::{Audio, FULL_SCALE_Q20, Mix, OutputChannels, SampleSource};

pub(crate) const PCM24_STEP_Q20: i64 = 4096;
const FLOAT_INPUT_LIMIT: u32 = 0x4100_0000; // 8.0, +18.06 dBFS
// Routed graphs can produce up to 16 * 2^52 Q20 units. A rendered artifact
// can be measured at this amplitude, but it cannot be mixed back in unchanged.
const FLOAT_LISTEN_LIMIT: u32 = 0x4b00_0000; // 2^23, or 2^58 Q20 units


pub(crate) struct WideAudio {
    rate: u32,
    channels: u16,
    format: wave::Format,
    samples: Vec<i64>,
}


pub(crate) enum SourceAudio {
    Pcm16(Audio),
    Wide(WideAudio),
}

impl SampleSource for SourceAudio {
    fn rate(&self) -> u32 {
        match self { Self::Pcm16(clip) => clip.sample_rate, Self::Wide(clip) => clip.rate }
    }
    fn channels(&self) -> u16 {
        match self { Self::Pcm16(clip) => clip.channels, Self::Wide(clip) => clip.channels }
    }
    fn sample_count(&self) -> usize {
        match self { Self::Pcm16(clip) => clip.samples.len(), Self::Wide(clip) => clip.samples.len() }
    }
    fn sample_q20(&self, index: usize) -> i64 {
        match self {
            Self::Pcm16(clip) => clip.sample_q20(index),
            Self::Wide(clip) => clip.samples[index],
        }
    }
    fn pcm16(&self) -> Option<&[i16]> {
        match self { Self::Pcm16(clip) => clip.pcm16(), Self::Wide(_) => None }
    }
}

impl SourceAudio {
    pub(crate) fn resident_bytes(&self) -> usize {
        match self {
            Self::Pcm16(clip) => clip.samples.len() * 2,
            Self::Wide(clip) => clip.samples.len() * 8,
        }
    }
    pub(crate) fn format_name(&self) -> &'static str {
        match self {
            Self::Pcm16(_) => "pcm16",
            Self::Wide(clip) => format_name(&clip.format),
        }
    }
}

pub(crate) fn pcm24_source_q20(rate: u32, channels: u16, samples: Vec<i64>) -> SourceAudio {
    SourceAudio::Wide(WideAudio { rate, channels, format: wave::Format::Pcm24, samples })
}

pub(crate) fn format_name(format: &wave::Format) -> &'static str {
    match format {
        wave::Format::Pcm16 => "pcm16",
        wave::Format::Pcm24 => "pcm24",
        wave::Format::Float32 => "float32",
    }
}

pub(crate) fn select_format(name: &str) -> Result<wave::Format, &'static str> {
    match name {
        "pcm16" => Ok(wave::Format::Pcm16),
        "pcm24" => Ok(wave::Format::Pcm24),
        "float32" => Ok(wave::Format::Float32),
        _ => Err("output format must be pcm16, pcm24 or float32"),
    }
}

// IEEE ties-to-even. Keeping this in integer arithmetic avoids differences
// in host casts, FPU modes, and subnormal treatment.
fn shift_even(magnitude: u64, bits: u32) -> u64 {
    if bits == 0 { return magnitude; }
    if bits >= 64 { return 0; }
    let truncated = magnitude >> bits;
    let mask = (1u64 << bits) - 1;
    let remainder = magnitude & mask;
    let halfway = 1u64 << (bits - 1);
    if remainder > halfway || (remainder == halfway && (truncated & 1) != 0) {
        truncated + 1
    } else { truncated }
}

fn float32_to_q20(bits: u32, passive: bool) -> Result<i64, &'static str> {
    let magnitude = bits & 0x7fff_ffff;
    let exponent = (magnitude >> 23) as i32;
    if exponent == 255 { return Err("float WAV contains NaN or infinity"); }
    if magnitude > if passive { FLOAT_LISTEN_LIMIT } else { FLOAT_INPUT_LIMIT } {
        return Err(if passive { "float WAV exceeds artifact measurement headroom" } else { "float WAV exceeds input headroom of +/-8" });
    }
    // Even the largest f32 subnormal is below half of one Q20 unit.
    if exponent == 0 { return Ok(0); }
    let significand = ((magnitude & 0x007f_ffff) | 0x0080_0000) as u64;
    // f32 magnitude = significand * 2^(biased exponent - 150).
    // Q20 PCM16 units = normalized float * 2^35.
    let shift = exponent - 115;
    let wide = if shift >= 0 { significand << shift as u32 }
        else { shift_even(significand, (-shift) as u32) } as i64;
    Ok(if (bits & 0x8000_0000) == 0 { wide } else { -wide })
}

fn q20_to_float32(sample: i64, shift: u32) -> u32 {
    if sample == 0 { return 0; }
    let magnitude = sample.unsigned_abs();
    let leading = 63 - magnitude.leading_zeros();
    let mut exponent = leading + 127 - 35 - shift;
    let mut significand = if leading > 23 { shift_even(magnitude, leading - 23) }
        else { magnitude << (23 - leading) };
    if significand == 1 << 24 {
        significand >>= 1;
        exponent += 1;
    }
    let sign = if sample < 0 { 0x8000_0000 } else { 0 };
    sign | (exponent << 23) | ((significand as u32) & 0x007f_ffff)
}

pub(crate) fn decode(data: &[u8]) -> Result<SourceAudio, &'static str> {
    let layout = wave::layout(data)?;
    let payload = &data[layout.offset..layout.offset + layout.sample_bytes];
    decode_payload(payload, &layout, false)
}

pub(crate) fn decoded_bytes(bytes: usize, format: &wave::Format) -> usize {
    let resident_width = if matches!(format, wave::Format::Pcm16) { 2 } else { 8 };
    bytes / format.bytes() as usize * resident_width
}

pub(crate) fn decode_payload(
    data: &[u8], layout: &wave::Layout, passive: bool,
) -> Result<SourceAudio, &'static str> {
    if data.len() % layout.frame_bytes() != 0 { return Err("WAV range contains a partial frame"); }
    if matches!(&layout.format, wave::Format::Pcm16) {
        let window = wave::Layout { rate: layout.rate, channels: layout.channels,
            format: layout.format, offset: 0, sample_bytes: data.len() };
        return Ok(SourceAudio::Pcm16(wave::decode_pcm16(data, &window)));
    }
    let width = layout.format.bytes() as usize;
    let mut samples = Vec::with_capacity(data.len() / width);
    let mut position = 0;
    while position < data.len() {
        let lo = data[position];
        let mid = data[position + 1];
        let hi = data[position + 2];
        let sample = if matches!(&layout.format, wave::Format::Pcm24) {
            // Copy the sign bit into the fourth byte for signed LE decoding.
            let sign = if hi & 0x80 == 0 { 0 } else { 255 };
            i32::from_le_bytes([lo, mid, hi, sign]) as i64 * PCM24_STEP_Q20
        } else {
            float32_to_q20(u32::from_le_bytes([lo, mid, hi, data[position + 3]]), passive)?
        };
        samples.push(sample);
        position += width;
    }
    Ok(SourceAudio::Wide(WideAudio {
        rate: layout.rate, channels: layout.channels, format: layout.format, samples,
    }))
}

pub(crate) fn preview_shift(source: &SourceAudio) -> u32 {
    if matches!(source, SourceAudio::Pcm16(_)) { return 0; }
    let mut low = 0;
    let mut high = 0;
    for i in 0..source.sample_count() {
        let sample = source.sample_q20(i);
        low = low.min(sample);
        high = high.max(sample);
    }
    let mut shift = 0;
    let mut divisor = audio::PCM_UNIT;
    while audio::rounded_ratio(low, divisor) < -32768 || audio::rounded_ratio(high, divisor) > 32767 {
        shift += 1;
        divisor *= 2;
    }
    shift
}

pub(crate) fn preview_pcm16(source: SourceAudio, shift: u32) -> Audio {
    let source = match source {
        SourceAudio::Pcm16(pcm) if shift == 0 => return pcm,
        other => other,
    };
    let mut samples = Vec::with_capacity(source.sample_count());
    let divisor = audio::PCM_UNIT << shift;
    for i in 0..source.sample_count() {
        let rounded = audio::rounded_ratio(source.sample_q20(i), divisor);
        // The common preview shift already puts both channels inside the PCM rails.
        samples.push(rounded.clamp(-32768, 32767) as i16);
    }
    Audio { sample_rate: source.rate(), channels: source.channels(), samples }
}

pub(crate) struct Meter {
    pub peak_q20_pcm: u64,
    pub over_full_scale: usize,
    pub clipped_samples: usize,
}

impl Meter {
    fn new() -> Self { Self { peak_q20_pcm: 0, over_full_scale: 0, clipped_samples: 0 } }

    fn add(&mut self, sample: i64, shift: u32) {
        let magnitude = sample.unsigned_abs();
        // Report integer Q20 peak, but classify overload at the exact midpoint.
        let peak = (magnitude + shift as u64) >> shift;
        if peak > self.peak_q20_pcm { self.peak_q20_pcm = peak; }
        if magnitude > (FULL_SCALE_Q20 as u64) << shift { self.over_full_scale += 1; }
    }
}

pub(crate) fn inspect(source: &SourceAudio) -> Meter {
    let mut meter = Meter::new();
    for i in 0..source.sample_count() {
        meter.add(source.sample_q20(i), 0);
    }
    meter
}

pub(crate) fn encode_master(mix: &Mix, format: &wave::Format, channels: OutputChannels) -> Result<(Vec<u8>, Meter), &'static str> {
    let float = match format {
        wave::Format::Pcm16 => return Err("PCM16 uses the interchange encoder"),
        wave::Format::Pcm24 => false,
        wave::Format::Float32 => true,
    };
    let frames = audio::mix_frames(mix);
    let width = format.bytes();
    let block = width * channels.count();
    let size = frames.len() as u32 * block as u32;
    let padding = size % 2;
    // Float WAV carries an 18-byte format header and a fact sample-count chunk.
    let header_size: u32 = if float { 58 } else { 44 };
    let mut out = Vec::with_capacity((size + padding + header_size) as usize);
    wave::add(&mut out, b"RIFF");
    wave::add(&mut out, &(size + padding + header_size - 8).to_le_bytes());
    wave::add(&mut out, b"WAVEfmt ");
    wave::add(&mut out, &(if float { 18u32 } else { 16u32 }).to_le_bytes());
    wave::add(&mut out, &(if float { 3u16 } else { 1u16 }).to_le_bytes());
    wave::add(&mut out, &channels.count().to_le_bytes());
    wave::add(&mut out, &mix.sample_rate.to_le_bytes());
    wave::add(&mut out, &(mix.sample_rate * block as u32).to_le_bytes());
    wave::add(&mut out, &block.to_le_bytes());
    wave::add(&mut out, &(width * 8).to_le_bytes());
    if float {
        wave::add(&mut out, &0u16.to_le_bytes());
        wave::add(&mut out, b"fact");
        wave::add(&mut out, &4u32.to_le_bytes());
        wave::add(&mut out, &(frames.len() as u32).to_le_bytes());
    }
    wave::add(&mut out, b"data");
    wave::add(&mut out, &size.to_le_bytes());
    let mut meter = Meter::new();
    audio::export_samples(mix, channels, |sample, shift| {
        meter.add(sample, shift);
        if float {
            wave::add(&mut out, &q20_to_float32(sample, shift).to_le_bytes());
        } else {
            let rounded = audio::rounded_ratio(sample, PCM24_STEP_Q20 << shift);
            let limited = if rounded > 8_388_607 {
                meter.clipped_samples += 1;
                8_388_607
            } else if rounded < -8_388_608 {
                meter.clipped_samples += 1;
                -8_388_608
            } else { rounded };
            let bytes = (limited as i32).to_le_bytes();
            wave::add(&mut out, &bytes[..3]);
        }
    });
    if padding != 0 { out.push(0); }
    Ok((out, meter))
}

// A bounded encoder for a known-length timeline. The caller controls the
// private sink and the commit edge; this type has no filesystem access.

pub(crate) struct StreamEncoder {
    format: wave::Format,
    channels: OutputChannels,
    frames: usize,
    written: usize,
    padded: bool,
    buffer: Vec<u8>,
    pub(crate) pcm: audio::Stats,
    pub(crate) wide: Meter,
}

impl StreamEncoder {
    pub(crate) fn new(rate: u32, frames: usize, format: wave::Format, channels: OutputChannels,
        emit: impl FnOnce(&[u8]) -> Result<(), &'static str>,
    ) -> Result<Self, &'static str> {
        if frames == 0 || frames > audio::MAX_FRAMES || !(8000..=96000).contains(&rate) {
            return Err("invalid stream WAV duration or sample rate");
        }
        let block = format.bytes() * channels.count();
        let size = (frames as u32).checked_mul(block as u32).ok_or("WAV exceeds RIFF size")?;
        let padding = size % 2;
        let float = matches!(format, wave::Format::Float32);
        let header_size = if float { 58u32 } else { 44u32 };
        let riff = size.checked_add(padding + header_size - 8).ok_or("WAV exceeds RIFF size")?;
        let mut header = Vec::with_capacity(header_size as usize);
        wave::add(&mut header, b"RIFF");
        wave::add(&mut header, &riff.to_le_bytes());
        wave::add(&mut header, b"WAVEfmt ");
        wave::add(&mut header, &(if float { 18u32 } else { 16u32 }).to_le_bytes());
        wave::add(&mut header, &(if float { 3u16 } else { 1u16 }).to_le_bytes());
        wave::add(&mut header, &channels.count().to_le_bytes());
        wave::add(&mut header, &rate.to_le_bytes());
        wave::add(&mut header, &(rate * block as u32).to_le_bytes());
        wave::add(&mut header, &block.to_le_bytes());
        wave::add(&mut header, &(format.bytes() * 8).to_le_bytes());
        if float {
            wave::add(&mut header, &0u16.to_le_bytes());
            wave::add(&mut header, b"fact");
            wave::add(&mut header, &4u32.to_le_bytes());
            wave::add(&mut header, &(frames as u32).to_le_bytes());
        }
        wave::add(&mut header, b"data");
        wave::add(&mut header, &size.to_le_bytes());
        emit(&header)?;
        Ok(Self { format, channels, frames, written: 0, padded: padding != 0,
            buffer: Vec::with_capacity(crate::effects::MAX_BLOCK_FRAMES * block as usize),
            pcm: audio::Stats { frames, peak: 0, clipped_samples: 0, sum_squares: 0 }, wide: Meter::new() })
    }

    fn add(&mut self, numerator: i64, shift: u32) {
        match self.format {
            wave::Format::Pcm16 => {
                let q = audio::rounded_ratio(numerator, audio::PCM_UNIT << shift);
                self.pcm.peak = self.pcm.peak.max(q.unsigned_abs());
                let safe = q.clamp(-32768, 32767);
                if q != safe { self.pcm.clipped_samples += 1; }
                self.pcm.sum_squares += safe.unsigned_abs() * safe.unsigned_abs();
                wave::add(&mut self.buffer, &(safe as i16).to_le_bytes());
            },
            wave::Format::Pcm24 => {
                self.wide.add(numerator, shift);
                let q = audio::rounded_ratio(numerator, PCM24_STEP_Q20 << shift);
                let safe = q.clamp(-8_388_608, 8_388_607);
                if q != safe { self.wide.clipped_samples += 1; }
                wave::add(&mut self.buffer, &(safe as i32).to_le_bytes()[..3]);
            },
            wave::Format::Float32 => {
                self.wide.add(numerator, shift);
                wave::add(&mut self.buffer, &q20_to_float32(numerator, shift).to_le_bytes());
            },
        }
    }

    pub(crate) fn push(&mut self, frames: &[(i64, i64)], emit: impl FnOnce(&[u8]) -> Result<(), &'static str>,
    ) -> Result<(), &'static str> {
        if frames.len() > crate::effects::MAX_BLOCK_FRAMES || frames.len() > self.frames - self.written {
            return Err("stream encoder received too many frames");
        }
        self.buffer.clear();
        for pair in frames {
            match self.channels {
                OutputChannels::Stereo => { self.add(pair.0, 0); self.add(pair.1, 0); },
                OutputChannels::Mono => self.add(pair.0 + pair.1, 1),
            }
        }
        emit(&self.buffer)?;
        self.written += frames.len();
        Ok(())
    }

    pub(crate) fn finish(&self, emit: impl FnOnce(&[u8]) -> Result<(), &'static str>) -> Result<(), &'static str> {
        if self.frames != self.written { return Err("unfinished streamed WAV"); }
        if self.padded { emit(&[0])?; }
        Ok(())
    }
}
