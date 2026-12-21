// Offline PCM analysis. Keep whole-file scans bounded and do not decode or
// read files here: callers supply a validated mono/stereo Audio buffer.
use crate::audio::{self, Audio, SampleSource};


pub const MAX_WAVEFORM_BINS: usize = 2048;
pub const MAX_RAIL_LOCATIONS: usize = 1024;
const PCM_FULL_SCALE: f64 = 32768.0;
const PCM_FULL_SCALE_RECIPROCAL: f64 = 0.000030517578125;
const PCM_FULL_SCALE_SQUARED: f64 = 1073741824.0;
const Q20_NORMALIZATION: f64 = 0.00000000002910383045673370361328125; // 2^-35

pub struct ChannelStats {
    pub peak_pcm: u16,
    pub sum_pcm: i64,
    pub sum_squares_pcm: u64,
    pub rms: f64,
    pub dc: f64,
    pub crest_db: Option<f64>,
    pub rail_samples: usize,
}

// Flat, bin-major/channel-minor output: stereo yields left and right records
// for each [first_frame, end_frame) interval on the original sample clock.
pub struct WaveBin {
    pub channel: u16,
    pub first_frame: usize,
    pub end_frame: usize,
    pub min_pcm: i16,
    pub max_pcm: i16,
    pub sum_squares_pcm: u64,
}

// A decoded sample at a PCM16 rail is a clipping candidate, not proof that
// it was clipped. Only the mixer can report actual pre-export saturation.
pub struct RailLocation {
    pub channel: u16,
    pub frame: usize,
}


pub struct Summary {
    pub sample_rate: u32,
    pub frames: usize,
    pub channels: Vec<ChannelStats>,
    pub waveform: Vec<WaveBin>,
    pub rail_locations: Vec<RailLocation>,
    pub omitted_rail_locations: usize,
}

pub(crate) struct WideChannel {
    pub peak_q20_pcm: u64,
    pub rms: f64,
    pub dc: f64,
    pub crest_db: Option<f64>,
    pub rail_samples: usize,
    pub over_full_scale: usize,
}

pub(crate) struct WideBin {
    pub channel: usize,
    pub first_frame: usize,
    pub end_frame: usize,
    pub min_q20_pcm: i64,
    pub max_q20_pcm: i64,
}


pub(crate) struct WideSummary {
    pub frames: usize,
    pub channels: Vec<WideChannel>,
    pub waveform: Vec<WideBin>,
    pub rail_locations: Vec<RailLocation>,
    pub omitted_rail_locations: usize,
}

#[derive(Clone, Copy)]
struct WideAccumulator {
    peak: u64,
    sum: f64,
    energy: f64,
    rails: usize,
    over_full_scale: usize,
}

const WIDE_EMPTY: WideAccumulator = WideAccumulator { peak: 0, sum: 0.0, energy: 0.0, rails: 0, over_full_scale: 0 };

#[derive(Clone, Copy)]
struct Accumulator {
    min_pcm: i16,
    max_pcm: i16,
    sum_pcm: i64,
    sum_squares_pcm: u64,
    rail_samples: usize,
}

const EMPTY: Accumulator = Accumulator {
    min_pcm: i16::MAX,
    max_pcm: i16::MIN,
    sum_pcm: 0,
    sum_squares_pcm: 0,
    rail_samples: 0,
};

#[inline(always)]
fn fadd(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) + (b)).to_bits())
}

#[inline(always)]
fn fsub(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) - (b)).to_bits())
}

#[inline(always)]
fn fmul(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) * (b)).to_bits())
}

#[inline(always)]
fn fdiv(a: f64, b: f64) -> f64 {
    f64::from_bits(((a) / (b)).to_bits())
}

fn wide_float(value: u64) -> f64 {
    // Narrow each half first: Rattle's cast to f64 must be exact.
    let hi = (value >> 32) as u32;
    let lo = (value & 0xffff_ffff) as u32;
    fadd(fmul(hi as f64, 4294967296.0), lo as f64)
}

fn signed_float(value: i64) -> f64 {
    let magnitude = wide_float(value.unsigned_abs());
    if value < 0 { fsub(0.0, magnitude) } else { magnitude }
}

fn normalized_q20(value: i64) -> f64 { fmul(signed_float(value), Q20_NORMALIZATION) }

fn energy_db(positive_energy: f64) -> f64 {
    fmul(4.342944819032518, positive_energy.ln())
}

fn describe_channel(sum: &Accumulator, frames: usize) -> ChannelStats {
    let peak_pcm = if frames == 0 { 0 } else {
        let low = sum.min_pcm as i32;
        let high = sum.max_pcm as i32;
        low.unsigned_abs().max(high.unsigned_abs()) as u16
    };
    let count = (frames as u32) as f64;
    let mean_square = if frames == 0 { 0.0 }
        else { fdiv(wide_float(sum.sum_squares_pcm), count) };
    let dc = if frames == 0 { 0.0 }
        else { fdiv(signed_float(sum.sum_pcm), fmul(count, PCM_FULL_SCALE)) };
    let peak = peak_pcm as f64;
    let crest_db = if mean_square == 0.0 { None }
        else { Some(energy_db(fdiv(fmul(peak, peak), mean_square))) };
    let full_scale_energy = fdiv(mean_square, PCM_FULL_SCALE_SQUARED);
    let rms = f64::from_bits((full_scale_energy).sqrt().to_bits());
    ChannelStats {
        peak_pcm,
        sum_pcm: sum.sum_pcm,
        sum_squares_pcm: sum.sum_squares_pcm,
        rms,
        dc,
        crest_db,
        rail_samples: sum.rail_samples,
    }
}


pub(crate) enum Scanned { Pcm16(Summary), Wide(WideSummary) }

// Same partitions, per-channel accumulation order and rail order for an
// arbitrary reader chunking and for the resident CLI/test callers.

pub(crate) struct Scan {
    rate: u32,
    frames: usize,
    channels: usize,
    frame: usize,
    bins: usize,
    partition: usize,
    first: usize,
    border: usize,
    pcm16: bool,
    pcm24: bool,
    rail_limit: usize,
    totals: [Accumulator; 2],
    partials: [Accumulator; 2],
    wide: [WideAccumulator; 2],
    low: [i64; 2],
    high: [i64; 2],
    narrow_bins: Vec<WaveBin>,
    wide_bins: Vec<WideBin>,
    rails: Vec<RailLocation>,
    omitted: usize,
}

impl Scan {
    pub(crate) fn new(rate: u32, frames: usize, channels: usize, bins: usize, rail_limit: usize,
                      pcm16: bool, pcm24: bool) -> Result<Self, &'static str> {
        if !(8000..=96000).contains(&rate) { return Err("analysis requires a sample rate in 8000..96000 Hz"); }
        if channels != 1 && channels != 2 { return Err("invalid analysis channel count"); }
        if bins > MAX_WAVEFORM_BINS { return Err("waveform bins must be 0..2048"); }
        if rail_limit > MAX_RAIL_LOCATIONS { return Err("rail location limit must be 0..1024"); }
        let bins = bins.min(frames);
        Ok(Self { rate, frames, channels, frame: 0, bins, partition: 0, first: 0, border: frames / bins.max(1),
                  pcm16, pcm24, rail_limit, totals: [EMPTY; 2], partials: [EMPTY; 2], wide: [WIDE_EMPTY; 2],
                  low: [i64::MAX; 2], high: [i64::MIN; 2],
                  narrow_bins: Vec::with_capacity(if pcm16 { bins * channels } else { 0 }),
                  wide_bins: Vec::with_capacity(if pcm16 { 0 } else { bins * channels }),
                  rails: Vec::new(), omitted: 0 })
    }

    fn mark_rail(&mut self, channel: usize) {
        if self.rails.len() < self.rail_limit {
            self.rails.push(RailLocation { channel: channel as u16, frame: self.frame });
        } else { self.omitted += 1; }
    }

    pub(crate) fn push(&mut self, row: &[i64; 2]) {
        for channel in 0..self.channels {
            if self.pcm16 {
                let sample = (row[channel] / audio::PCM_UNIT) as i16;
                let total = &mut self.partials[channel];
                total.min_pcm = total.min_pcm.min(sample);
                total.max_pcm = total.max_pcm.max(sample);
                let value = sample as i64;
                total.sum_pcm += value;
                total.sum_squares_pcm += (value * value) as u64;
                if sample == i16::MIN || sample == i16::MAX {
                    total.rail_samples += 1;
                    self.mark_rail(channel);
                }
            } else {
                let sample = row[channel];
                self.low[channel] = self.low[channel].min(sample);
                self.high[channel] = self.high[channel].max(sample);
                let total = &mut self.wide[channel];
                let magnitude = sample.unsigned_abs();
                total.peak = total.peak.max(magnitude);
                let value = normalized_q20(sample);
                total.sum = fadd(total.sum, value);
                total.energy = fadd(total.energy, fmul(value, value));
                if magnitude > audio::FULL_SCALE_Q20 as u64 { total.over_full_scale += 1; }
                if self.pcm24 && (sample == -audio::FULL_SCALE_Q20 || sample == audio::FULL_SCALE_Q20 - 4096) {
                    total.rails += 1;
                    self.mark_rail(channel);
                }
            }
        }
        self.frame += 1;
        if self.frame != self.border { return; }
        for channel in 0..self.channels {
            if self.pcm16 {
                let partial = &self.partials[channel];
                let total = &mut self.totals[channel];
                total.min_pcm = total.min_pcm.min(partial.min_pcm);
                total.max_pcm = total.max_pcm.max(partial.max_pcm);
                total.sum_pcm += partial.sum_pcm;
                total.sum_squares_pcm += partial.sum_squares_pcm;
                total.rail_samples += partial.rail_samples;
                if self.bins != 0 {
                    self.narrow_bins.push(WaveBin {
                        channel: channel as u16, first_frame: self.first, end_frame: self.frame,
                        min_pcm: partial.min_pcm, max_pcm: partial.max_pcm, sum_squares_pcm: partial.sum_squares_pcm,
                    });
                }
            } else if self.bins != 0 {
                self.wide_bins.push(WideBin { channel, first_frame: self.first, end_frame: self.frame,
                                            min_q20_pcm: self.low[channel], max_q20_pcm: self.high[channel] });
            }
        }
        self.partials = [EMPTY; 2];
        self.low = [i64::MAX; 2];
        self.high = [i64::MIN; 2];
        self.first = self.frame;
        self.partition += 1;
        if self.partition < self.bins { self.border = (self.partition + 1) * self.frames / self.bins; }
    }

    pub(crate) fn finish(self) -> Result<Scanned, &'static str> {
        if self.frame != self.frames { return Err("incomplete analysis frame stream"); }
        if self.pcm16 {
            let mut channels = Vec::with_capacity(self.channels);
            for channel in 0..self.channels { channels.push(describe_channel(&self.totals[channel], self.frames)); }
            Ok(Scanned::Pcm16(Summary { sample_rate: self.rate, frames: self.frames, channels,
                 waveform: self.narrow_bins, rail_locations: self.rails, omitted_rail_locations: self.omitted }))
        } else {
            let count = (self.frames.max(1) as u32) as f64;
            let mut channels = Vec::with_capacity(self.channels);
            for channel in 0..self.channels {
                let total = &self.wide[channel];
                let mean_square = fdiv(total.energy, count);
                let peak = fmul(wide_float(total.peak), Q20_NORMALIZATION);
                let crest_db = if mean_square == 0.0 { None }
                    else { Some(energy_db(fdiv(fmul(peak, peak), mean_square))) };
                channels.push(WideChannel { peak_q20_pcm: total.peak,
                    rms: f64::from_bits((mean_square).sqrt().to_bits()), dc: fdiv(total.sum, count),
                    crest_db, rail_samples: total.rails, over_full_scale: total.over_full_scale });
            }
            Ok(Scanned::Wide(WideSummary { frames: self.frames, channels, waveform: self.wide_bins,
                 rail_locations: self.rails, omitted_rail_locations: self.omitted }))
        }
    }
}

fn scan_source(source: &impl SampleSource, bins: usize, rail_limit: usize, pcm16: bool, pcm24: bool) -> Result<Scanned, &'static str> {
    let frames = audio::pcm_frames(source)?;
    let channels = source.channels() as usize;
    let mut scan = Scan::new(source.rate(), frames, channels, bins, rail_limit, pcm16, pcm24)?;
    for frame in 0..frames {
        let mut row = [0; 2];
        for c in 0..channels { row[c] = source.sample_q20(frame * channels + c); }
        scan.push(&row);
    }
    scan.finish()
}

pub fn summarize(audio: &Audio, bins: usize, rail_limit: usize) -> Result<Summary, &'static str> {
    match scan_source(audio, bins, rail_limit, true, false)? {
        Scanned::Pcm16(value) => Ok(value), _ => Err("invalid PCM16 analysis state"),
    }
}

pub(crate) fn summarize_q20(source: &impl SampleSource, bins: usize, rail_limit: usize, pcm24: bool) -> Result<WideSummary, &'static str> {
    match scan_source(source, bins, rail_limit, false, pcm24)? {
        Scanned::Wide(value) => Ok(value), _ => Err("invalid wide analysis state"),
    }
}

pub struct TruePeak {
    // Per-channel values; silence is None, not a JSON infinity or a fake zero.
    pub channel_dbtp: Vec<Option<f64>>,
    pub max_dbtp: Option<f64>,
}

// ITU-R BS.1770-5 Annex 2 4-phase FIR in exact Q13. The two other phases
// are the reversals of these two. Input to this FIR is kept within ±2^45
// so 12 taps times the largest coefficient and input fit within signed i64.
const TRUE_PEAK_PHASE_0: [i32; 12] = [14, 90, -161, 272, -487, 1125, 7964, -838, 390, -218, 122, -68];
const TRUE_PEAK_PHASE_1: [i32; 12] = [-239, 240, -424, 730, -1364, 3810, 6388, -1641, 832, -477, 271, -155];
const TRUE_PEAK_TAPS: usize = 12;

fn phase_peak(padded: &[i64; TRUE_PEAK_TAPS]) -> u64 {
    let mut sums = [0i64; 4];
    for tap in 0..TRUE_PEAK_TAPS {
        let forward = padded[tap];
        let reverse = padded[TRUE_PEAK_TAPS - 1 - tap];
        let first = TRUE_PEAK_PHASE_0[tap] as i64;
        let second = TRUE_PEAK_PHASE_1[tap] as i64;
        sums[0] += forward * first;
        sums[1] += forward * second;
        sums[2] += reverse * second;
        sums[3] += reverse * first;
    }
    sums[0].unsigned_abs().max(sums[1].unsigned_abs())
        .max(sums[2].unsigned_abs()).max(sums[3].unsigned_abs())
}

fn peak_db(q13: u64, shift: u32) -> Option<f64> {
    if q13 == 0 { None }
    else {
        let max_code = (audio::FULL_SCALE_Q20 as u64 >> shift) * 8192;
        let amplitude = fdiv(wide_float(q13), wide_float(max_code));
        Some(energy_db(fmul(amplitude, amplitude)))
    }
}

// Both resident and streamed measurements share the same FIR state and flush.
// Outside the selected programme is silence, including the right FIR tail.
struct PeakState {
    channels: usize,
    shift: u32,
    padded: [[i64; TRUE_PEAK_TAPS]; 2],
    peak_q13: [u64; 2],
    original: [u64; 2],
}

impl PeakState {
    fn new(channels: usize, shift: u32) -> Self {
        Self { channels, shift, padded: [[0; TRUE_PEAK_TAPS]; 2],
               peak_q13: [0; 2], original: [0; 2] }
    }

    fn push(&mut self, row: &[i64; 2]) {
        for channel in 0..self.channels {
            let sample = row[channel];
            self.original[channel] = self.original[channel].max(sample.unsigned_abs());
            let padded = &mut self.padded[channel];
            for tap in 0..TRUE_PEAK_TAPS - 1 {
                padded[tap] = padded[tap + 1];
            }
            padded[TRUE_PEAK_TAPS - 1] = sample / (1i64 << self.shift);
            self.peak_q13[channel] = self.peak_q13[channel].max(phase_peak(padded));
        }
    }

    fn finish(mut self) -> TruePeak {
        for _ in 0..TRUE_PEAK_TAPS - 1 { self.push(&[0; 2]); }
        let mut channel_dbtp = Vec::with_capacity(self.channels);
        let mut max_dbtp = None;
        for c in 0..self.channels {
            let fir_db = peak_db(self.peak_q13[c], self.shift);
            let sample_db = if self.original[c] == 0 { None } else {
                let amplitude = fmul(wide_float(self.original[c]), Q20_NORMALIZATION);
                Some(energy_db(fmul(amplitude, amplitude)))
            };
            let v = max_db(fir_db, sample_db);
            max_dbtp = max_db(max_dbtp, v);
            channel_dbtp.push(v);
        }
        TruePeak { channel_dbtp, max_dbtp }
    }
}

fn peak_shift(maximum: u64) -> u32 {
    let mut shift = 0;
    while maximum >> shift > 1 << 45 { shift += 1; }
    shift
}

fn peak_rate(rate: u32) -> bool { rate == 48000 || rate == 96000 }

pub(crate) fn true_peak(source: &impl SampleSource) -> Result<TruePeak, &'static str> {
    let frames = audio::pcm_frames(source)?;
    if !peak_rate(source.rate()) { return Err("true peak requires 48000 or 96000 Hz"); }
    let channels = source.channels() as usize;
    let shift = if source.pcm16().is_some() { 20 } else {
        let mut maximum = 0;
        for i in 0..source.sample_count() { maximum = maximum.max(source.sample_q20(i).unsigned_abs()); }
        peak_shift(maximum)
    };
    let mut state = PeakState::new(channels, shift);
    for frame in 0..frames {
        let mut row = [0; 2];
        for c in 0..channels { row[c] = source.sample_q20(frame * channels + c); }
        state.push(&row);
    }
    Ok(state.finish())
}

fn max_db(a: Option<f64>, b: Option<f64>) -> Option<f64> {
    match (a, b) {
        (Some(a), Some(b)) => Some(a.max(b)),
        (Some(a), None) => Some(a),
        (None, b) => b,
    }
}

pub struct Loudness {
    pub integrated_lufs: Option<f64>,
    pub complete_blocks: usize,
    pub absolute_blocks: usize,
    pub gated_blocks: usize,
}

#[derive(Clone, Copy)]
struct BiquadCoefficients {
    b: [f64; 3],
    a: [f64; 2],
}

#[derive(Clone, Copy)]
struct BiquadState {
    z1: f64,
    z2: f64,
}

const ZERO_STATE: BiquadState = BiquadState { z1: 0.0, z2: 0.0 };
const FILTER_REFERENCE_LUFS: f64 = -0.691;
const ABSOLUTE_GATE_ENERGY: f64 = 1.1724653045822981e-7; // -70 LUFS
const RELATIVE_GATE_ENERGY_RATIO: f64 = 0.1; // -10 LU

fn k_weighting(rate: u32) -> Result<(BiquadCoefficients, BiquadCoefficients), &'static str> {
    // ITU-R BS.1770-5 Annex 1 tables 1/2 at 48 kHz. Other sample rates
    // use the equivalent bilinear design parameters from libebur128.
    let (b, a, rlb_a) = match rate {
        44100 => (
            [1.5308412300503478, -2.6509799951547297, 1.169079079921587],
            [-1.6636551132560204, 0.7125954280732254],
            [-1.989169673629796, 0.9891990357870393],
        ),
        48000 => (
            [1.53512485958697, -2.69169618940638, 1.19839281085285],
            [-1.69065929318241, 0.73248077421585],
            [-1.99004745483398, 0.99007225036621],
        ),
        96000 => (
            [1.5597142289757966, -2.9267415782510824, 1.3782612023158187],
            [-1.8446094698901085, 0.8558433229306412],
            [-1.9950175447247156, 0.9950237590409233],
        ),
        _ => return Err("integrated loudness requires 44100, 48000, or 96000 Hz"),
    };
    Ok((
        BiquadCoefficients { b, a },
        BiquadCoefficients { b: [1.0, -2.0, 1.0], a: rlb_a },
    ))
}

#[inline(always)]
fn filter(input: f64, eq: &BiquadCoefficients, state: &mut BiquadState) -> f64 {
    let output = fadd(fmul(input, eq.b[0]), state.z1);
    state.z1 = fadd(fsub(fmul(input, eq.b[1]), fmul(output, eq.a[0])), state.z2);
    state.z2 = fsub(fmul(input, eq.b[2]), fmul(output, eq.a[1]));
    output
}

// One state for the specified programme. Never restart a filter at an I/O
// boundary or average local LUFS. The only programme-size dependent storage
// is one f64 per complete 100 ms gate step above the absolute floor.

struct LoudnessState {
    shelf: BiquadCoefficients,
    high_pass: BiquadCoefficients,
    shelf_state: [BiquadState; 2],
    high_pass_state: [BiquadState; 2],
    channels: usize,
    hop_size: usize,
    in_hop: usize,
    hops: usize,
    hop_square_sum: f64,
    recent_hops: [f64; 4],
    energies: Vec<f64>,
    above_absolute_total: f64,
}

impl LoudnessState {
    fn new(rate: u32, channels: usize) -> Result<Self, &'static str> {
        let (shelf, high_pass) = k_weighting(rate)?;
        Ok(Self { shelf, high_pass, shelf_state: [ZERO_STATE; 2], high_pass_state: [ZERO_STATE; 2],
                  channels, hop_size: (rate / 10) as usize, in_hop: 0, hops: 0,
                  hop_square_sum: 0.0, recent_hops: [0.0; 4], energies: Vec::new(),
                  above_absolute_total: 0.0 })
    }

    fn push(&mut self, row: &[i64; 2]) {
        for channel in 0..self.channels {
            let filtered = filter(normalized_q20(row[channel]), &self.shelf, &mut self.shelf_state[channel]);
            let weighted = filter(filtered, &self.high_pass, &mut self.high_pass_state[channel]);
            self.hop_square_sum = fadd(self.hop_square_sum, fmul(weighted, weighted));
        }
        self.in_hop += 1;
        if self.in_hop != self.hop_size { return; }
        self.recent_hops[self.hops % 4] = self.hop_square_sum;
        self.in_hop = 0;
        self.hop_square_sum = 0.0;
        self.hops += 1;
        if self.hops < 4 { return; }
        let window_frames = ((self.hop_size * 4) as u32) as f64;
        let blocks = &self.recent_hops;
        let sum = fadd(fadd(blocks[0], blocks[1]), fadd(blocks[2], blocks[3]));
        let energy = fdiv(sum, window_frames);
        if energy > ABSOLUTE_GATE_ENERGY {
            self.energies.push(energy);
            self.above_absolute_total = fadd(self.above_absolute_total, energy);
        }
    }

    fn finish(self) -> Loudness {
        let mut report = Loudness { integrated_lufs: None, complete_blocks: self.hops.saturating_sub(3),
                                    absolute_blocks: self.energies.len(), gated_blocks: 0 };
        if self.energies.is_empty() { return report; }
        let count = (self.energies.len() as u32) as f64;
        let cutoff = fmul(fdiv(self.above_absolute_total, count), RELATIVE_GATE_ENERGY_RATIO);
        let mut gated_total = 0.0;
        for energy in &self.energies {
            if *energy > cutoff {
                gated_total = fadd(gated_total, *energy);
                report.gated_blocks += 1;
            }
        }
        if report.gated_blocks != 0 {
            let mean = fdiv(gated_total, (report.gated_blocks as u32) as f64);
            report.integrated_lufs = Some(fadd(FILTER_REFERENCE_LUFS, energy_db(mean)));
        }
        report
    }
}

pub(crate) fn integrated_loudness(source: &impl SampleSource) -> Result<Loudness, &'static str> {
    let frames = audio::pcm_frames(source)?;
    let channels = source.channels() as usize;
    let mut state = LoudnessState::new(source.rate(), channels)?;
    let complete = frames / state.hop_size * state.hop_size;
    for frame in 0..complete {
        let mut row = [0; 2];
        for c in 0..channels { row[c] = source.sample_q20(frame * channels + c); }
        state.push(&row);
    }
    Ok(state.finish())
}

pub(crate) struct ProgrammeReport {
    pub peak: Result<TruePeak, &'static str>,
    pub loudness: Result<Loudness, &'static str>,
}


pub(crate) struct Programme {
    channels: usize,
    peak: Option<PeakState>,
    loudness: Option<LoudnessState>,
    maximum: u64,
    defer_peak: bool,
}

impl Programme {
    pub(crate) fn new(rate: u32, channels: usize, pcm16: bool) -> Self {
        let peak = if !peak_rate(rate) { None }
            else { Some(PeakState::new(channels, if pcm16 { 20 } else { 0 })) };
        Self { channels, peak, loudness: LoudnessState::new(rate, channels).ok(),
               maximum: 0, defer_peak: false }
    }

    pub(crate) fn push(&mut self, row: &[i64; 2]) {
        if let Some(loudness) = &mut self.loudness { loudness.push(row); }
        if let Some(peak) = &mut self.peak {
            // Native PCM16/24 never need this replay. Exceptional float
            // artifacts do, because one global shift is part of the FIR.
            for c in 0..self.channels { self.maximum = self.maximum.max(row[c].unsigned_abs()); }
            if self.maximum >> peak.shift > 1 << 45 { self.defer_peak = true; }
            if !self.defer_peak { peak.push(row); }
        }
    }

    pub(crate) fn needs_peak_replay(&self) -> bool { self.defer_peak }

    pub(crate) fn begin_peak_replay(&mut self) {
        self.peak = Some(PeakState::new(self.channels, peak_shift(self.maximum)));
        self.defer_peak = false;
    }

    pub(crate) fn push_peak_replay(&mut self, row: &[i64; 2]) -> Result<(), &'static str> {
        let peak = self.peak.as_mut().ok_or("missing true peak replay state")?;
        // A modified input must not overrun the fixed-point FIR headroom,
        // even if the host's rendition happened to reuse archive metadata.
        for c in 0..self.channels {
            if row[c].unsigned_abs() > self.maximum { return Err("source changed during true peak replay"); }
        }
        peak.push(row);
        Ok(())
    }

    pub(crate) fn finish(self) -> ProgrammeReport {
        let peak = if self.defer_peak { Err("true peak replay not complete") } else {
            self.peak.map(|value| value.finish()).ok_or("true peak requires 48000 or 96000 Hz")
        };
        let loudness = self.loudness.map(|value| value.finish())
            .ok_or("integrated loudness requires 44100, 48000, or 96000 Hz");
        ProgrammeReport { peak, loudness }
    }
}

fn test_matches(measurement: Option<f64>, expected: f64, tolerance: f64) -> bool {
    measurement.map_or(false, |value| fsub(value, expected).abs() <= tolerance)
}

fn append_test_tone(
    audio: &mut Audio, frames: usize, frequency: f64, amplitude: f64, phase: f64, fade: usize,
) {
    let rate = audio.sample_rate as usize;
    let step = fdiv(fmul(6.283185307179586, frequency), audio.sample_rate as f64);
    for frame in 0..frames {
        let envelope = if fade == 0 { 1.0 } else {
            let edge_distance = frame.min(frames - 1 - frame).min(fade);
            fdiv((edge_distance as u32) as f64, (fade as u32) as f64)
        };
        let angle = fadd(fmul(((frame % rate) as u32) as f64, step), phase);
        let value = fmul(PCM_FULL_SCALE, fmul(fmul(amplitude, envelope), angle.sin()));
        let sample: i16 = (value.round().min(32767.0).max(-32768.0)) as i16;
        for _ in 0..audio.channels {
            audio.samples.push(sample);
        }
    }
}

pub(crate) fn selftest() -> Result<(), &'static str> {
    let clip = Audio {
        sample_rate: 48000, channels: 2,
        samples: vec![-32768, 900, 0, 1200, 32767, 100, -200, -100, -100, -300],
    };
    let report = summarize(&clip, 2, 1)?;
    assert!(report.frames == 5 && report.channels.len() == 2 && report.waveform.len() == 4);
    assert!(report.waveform[0].first_frame == 0 && report.waveform[0].end_frame == 2);
    assert!(report.waveform[2].first_frame == 2 && report.waveform[2].end_frame == 5);
    assert!(report.waveform[0].min_pcm == -32768 && report.waveform[0].max_pcm == 0);
    assert!(report.waveform[0].sum_squares_pcm == 1_073_741_824);
    assert!(report.waveform[1].channel == 1 && report.waveform[1].sum_squares_pcm == 2_250_000);
    assert!(report.waveform[2].min_pcm == -200 && report.waveform[2].max_pcm == 32767);
    assert!(report.channels[0].peak_pcm == 32768 && report.channels[0].sum_pcm == -301);
    assert!(test_matches(Some(report.channels[0].dc), -0.001837158203125, 1e-14));
    assert!(report.channels[0].rail_samples == 2 && report.channels[1].rail_samples == 0);
    assert!(test_matches(Some(report.channels[1].rms), 0.020966264693991293, 1e-10));
    assert!(test_matches(report.channels[1].crest_db, 4.844204934611619, 1e-8));
    assert!(report.rail_locations.len() == 1 && report.rail_locations[0].frame == 0);
    assert!(report.rail_locations[0].channel == 0 && report.omitted_rail_locations == 1);
    assert!(summarize(&clip, 0, 2)?.rail_locations[1].frame == 2);
    assert!(summarize(&clip, 20, 0)?.waveform.len() == 10);
    assert!(summarize(&clip, 2049, 0).is_err());
    assert!(summarize(&clip, 0, 1025).is_err());
    let invalid = Audio { sample_rate: 48000, channels: 2, samples: vec![1] };
    assert!(summarize(&invalid, 0, 0).is_err());

    let empty = Audio { sample_rate: 48000, channels: 1, samples: Vec::new() };
    let empty_summary = summarize(&empty, 20, 10)?;
    assert!(empty_summary.channels[0].crest_db.is_none() && empty_summary.waveform.is_empty());
    assert!(true_peak(&empty)?.max_dbtp.is_none());
    assert!(integrated_loudness(&empty)?.integrated_lufs.is_none());

    // Tech 3341 calibration tone, scaled to the level of test case 1.
    for rate in [44100, 48000, 96000] {
        let mut tone = Audio { sample_rate: rate, channels: 2, samples: Vec::new() };
        append_test_tone(&mut tone, rate as usize, 1000.0, 0.0707945784384138, 0.0, 0);
        let measured = integrated_loudness(&tone)?;
        assert!(test_matches(measured.integrated_lufs, -23.0, 0.1));
        assert!(measured.complete_blocks == 7 && measured.gated_blocks == 7);
    }

    // Tech 3341 case 16: sample peak is about -9 dBFS, but intersample peak is -6 dBTP.
    let mut half = Audio { sample_rate: 48000, channels: 2, samples: Vec::new() };
    append_test_tone(&mut half, 2400, 12000.0, 0.50, 0.7853981633974483, 480);
    let intersample = true_peak(&half)?;
    assert!(test_matches(intersample.max_dbtp, -6.1, 0.3));
    assert!(intersample.channel_dbtp[0] == intersample.channel_dbtp[1]);
    assert!(summarize(&half, 0, 0)?.channels[0].peak_pcm == 11585);
    assert!(integrated_loudness(&half)?.complete_blocks == 0);

    let mut toggled = Audio { sample_rate: 48000, channels: 2, samples: Vec::new() };
    append_test_tone(&mut toggled, 48000, 1000.0, 0.000251188643150958, 0.0, 0); // -72 dBFS
    append_test_tone(&mut toggled, 48000, 1000.0, 0.01584893192461114, 0.0, 0); // -36 dBFS
    append_test_tone(&mut toggled, 96000, 1000.0, 0.0707945784384138, 0.0, 0); // -23 dBFS
    let weighted = integrated_loudness(&toggled)?;
    assert!(weighted.complete_blocks == 37 && weighted.absolute_blocks == 30 && weighted.gated_blocks == 20);
    assert!(test_matches(weighted.integrated_lufs, -23.315, 0.02));
    assert!(true_peak(&Audio { sample_rate: 44100, channels: 1, samples: vec![0] }).is_err());
    assert!(integrated_loudness(&Audio { sample_rate: 32000, channels: 1, samples: vec![0] }).is_err());
    Ok(())
}
