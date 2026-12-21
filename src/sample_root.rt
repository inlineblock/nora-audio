// Pure, bounded measurement on an isolated mono analysis view at 12 kHz.
// The host must use the existing scoped source/refill and sinc conversion.
// MIDI declaration and filename do not enter the estimator.
use crate::effects::{fadd, fdiv, fmul, fsub};

pub(crate) const RATE: u32 = 12_000;
pub(crate) const MAX_INPUT: usize = 16_800; // 1.4 seconds
const WIDTH: usize = 1_440; // 120 milliseconds
const ANALYSIS: usize = 11_400;
const LEVEL: usize = 120;
const LAGS: usize = 451;
const FIRST: usize = 6;
const SUPPORT: usize = WIDTH - (LAGS - 1);
const F0_LOW: f64 = 26.7;
const F0_HIGH: f64 = 2100.0;
const LOUDNESS_FLOOR: f64 = 0.0001;
const MIN_PERIODICITY: f64 = 0.83;
const PERIOD_TOLERANCE: f64 = 45.0;

#[derive(Clone, Copy)]
struct Evidence { hz: f64, periodicity: f64 }
const EMPTY: Evidence = Evidence { hz: 0.0, periodicity: 0.0 };

pub(crate) struct Estimate {
    pub(crate) hz: f64,
    pub(crate) nearest_midi: u8,
    pub(crate) periodicity: f64,
    pub(crate) spread_cents: f64,
    pub(crate) evidence_windows: usize,
    pub(crate) periodic_windows: usize,
}

pub(crate) enum Reading { Measured(Estimate), Ambiguous(&'static str) }

fn cents_ratio(a: f64, b: f64) -> f64 { fmul(1200.0, fdiv(a,b).log2()) }

fn rms(samples: &[f64]) -> f64 {
    let mut sum = 0.0;
    for &sample in samples { sum = fadd(sum, fmul(sample, sample)); }
    fdiv(sum, samples.len() as u32 as f64).sqrt()
}

// Normalized adjacent-lag distance with equal support and a rolling shifted
// energy denominator. Prefer the earliest sufficiently strong periodic
// minimum to harmonics or multi-period matches. Fixed 11 KiB statistics plus
// one 11 KiB scratch window; no allocation or transform plan per probe.
fn within(window: &[f64], check: &impl Fn() -> Result<(), &'static str>) -> Result<Option<Evidence>, &'static str> {
    let mut mean = 0.0;
    for &s in window { mean = fadd(mean, s); }
    mean = fdiv(mean, WIDTH as u32 as f64);
    let mut centered = [0.0; WIDTH];
    let mut reference = 0.0;
    for (i, &s) in window.iter().enumerate() {
        let value = fsub(s,mean);
        centered[i] = value;
        if i < SUPPORT { reference = fadd(reference, fmul(value,value)); }
    }
    if reference < 1e-8 { return Ok(None); }
    let mut energy = reference;
    let mut totals = 0.0;
    let mut scores = [1.0; LAGS];
    let mut correlations = [0.0; LAGS];
    let mut lowest: f64 = 1.0;
    let mut above_supported_band: f64 = 1.0;
    let mut candidates = [0.0; LAGS];
    for k in 1..LAGS {
        if k % 32 == 1 { check()?; }
        let mut cross = 0.0;
        let mut index = 0;
        while index < SUPPORT {
            cross = fadd(cross, fmul(centered[index], centered[index + k]));
            index += 1;
        }
        energy = fsub(energy, fmul(centered[k-1],centered[k-1]));
        let incoming = centered[SUPPORT + k - 1];
        energy = fadd(energy, fmul(incoming,incoming)).max(0.0);
        let delta = fsub(fadd(reference, energy), fmul(2.0, cross)).max(0.0);
        totals = fadd(totals, delta);
        scores[k] = fdiv(fmul(delta,k as u32 as f64),totals.max(1e-30));
        correlations[k] = fdiv(cross, fmul(reference,energy).sqrt().max(1e-30));
        let j = k - 1;
        if j >= 3 && scores[j] < 0.20 && correlations[j] >= MIN_PERIODICITY &&
            scores[j] <= scores[j-1] && scores[j] < scores[k] {
            if j < FIRST {
                above_supported_band = above_supported_band.min(scores[j]);
                continue;
            }
            let top = fmul(0.5, fsub(scores[j-1],scores[j+1]));
            let denom = fsub(fadd(scores[j-1],scores[j+1]),fmul(2.0,scores[j]));
            let between = if denom <= 1e-15 { 0.0 } else { fdiv(top,denom).max(-0.5).min(0.5) };
            let hz = fdiv(RATE as f64,fadd(j as u32 as f64,between));
            if hz >= F0_LOW && hz <= F0_HIGH {
                lowest = lowest.min(scores[j]);
                candidates[j] = hz;
            }
        }
    }
    // Stronger native periods above the trustworthy range would otherwise
    // masquerade as valid roots at multiples of their time period.
    if above_supported_band < 1.0 && above_supported_band <= fadd(lowest,0.075) { return Ok(None); }
    for i in FIRST..LAGS - 1 {
        if candidates[i] != 0.0 && scores[i] <= fadd(lowest,0.075) {
            return Ok(Some(Evidence { hz: candidates[i], periodicity: correlations[i].min(1.0) }));
        }
    }
    Ok(None)
}

// Relative to observed onset; demands two overlapping or independent
// periodic windows and at least 75% agreement. No file I/O, heap or spectrum
// report here. This is a measurement of monophonic data, not a probability.
pub(crate) fn measure(samples: &[f64], check: &impl Fn() -> Result<(), &'static str>) -> Result<Reading, &'static str> {
    check()?;
    let samples = &samples[..samples.len().min(MAX_INPUT)];
    if samples.len() < WIDTH + 540 { return Ok(Reading::Ambiguous("too_short")); }
    if samples.iter().any(|s| !s.is_finite() || s.abs() > 64.0) {
        return Ok(Reading::Ambiguous("invalid_audio"));
    }
    let peak = samples.chunks_exact(LEVEL).map(rms).fold(0.0, f64::max);
    if peak < LOUDNESS_FLOOR { return Ok(Reading::Ambiguous("silent")); }
    let onset_floor = LOUDNESS_FLOOR.max(fmul(peak,0.055));
    let onset = match samples.chunks_exact(LEVEL).position(|c| rms(c) > onset_floor) {
        Some(i) => i * LEVEL,
        None => return Ok(Reading::Ambiguous("silent")),
    };
    let end = samples.len().min(onset + ANALYSIS);
    let floor = LOUDNESS_FLOOR.max(fmul(peak,0.035));
    let mut observations = [EMPTY; 8];
    let mut len = 0;
    for offset in [240,540,900,1440,2160,3240,4800,6960] {
        let start = onset + offset;
        if start + WIDTH > end { continue; }
        let window = &samples[start..start+WIDTH];
        if rms(window) < floor { continue; }
        if let Some(hit) = within(window, check)? { observations[len]=hit; len += 1; }
    }
    if len < 2 { return Ok(Reading::Ambiguous("insufficient_periodic_windows")); }
    let windows = &observations[..len];
    let mut champion = [EMPTY; 8];
    let mut count = 0;
    let mut champion_strength = 0.0;
    for seed in windows {
        let mut group = [EMPTY; 8];
        let mut size = 0;
        let mut strength = 0.0;
        for &p in windows {
            if cents_ratio(p.hz,seed.hz).abs() < PERIOD_TOLERANCE {
                group[size] = p;
                size += 1;
                strength = fadd(strength,p.periodicity);
            }
        }
        if size > count || (size == count && strength > champion_strength) {
            champion = group;
            count = size;
            champion_strength = strength;
        }
    }
    let champion = &mut champion[..count];
    if count < 2 || count * 4 < len * 3 { return Ok(Reading::Ambiguous("unstable_period")); }
    champion.sort_unstable_by(|a,b| a.hz.total_cmp(&b.hz));
    let median = |v1: f64,v2: f64| if count % 2 == 0 { fmul(fadd(v1,v2),0.5) } else { v2 };
    let hz = median(champion[(count-1)/2].hz,champion[count/2].hz);
    let spread = cents_ratio(champion[0].hz,hz).abs().max(cents_ratio(champion[count-1].hz,hz).abs());
    champion.sort_unstable_by(|a,b| a.periodicity.total_cmp(&b.periodicity));
    let pitch = fadd(69.0,fmul(12.0,fdiv(hz,440.0).log2()));
    // Lowest key whose upper midpoint exceeds the measured MIDI position.
    // Halfway ties choose the upper key. Avoid private float-cast intrinsics.
    let mut key = 0u8;
    while key < 127 && pitch >= fadd(key as f64,0.5) { key += 1; }
    Ok(Reading::Measured(Estimate { hz, nearest_midi: key,
        periodicity: median(champion[(count-1)/2].periodicity,champion[count/2].periodicity),
        spread_cents: spread, evidence_windows: count, periodic_windows: len }))
}

// Declaration is strictly for this comparison, never a hint to measure().
pub(crate) fn offset_cents(reading: &Estimate, declared_midi: u8) -> f64 {
    let ideal = fmul(440.0,fdiv(fsub(declared_midi as f64,69.0),12.0).exp2());
    cents_ratio(reading.hz,ideal)
}

pub(crate) fn selftest() -> Result<(), &'static str> {
    const T: f64 = 6.283185307179586;
    let note = |f1: f64,f2: f64,a1: f64,a2: f64| -> Vec<f64> {
        (0..RATE).map(|i| {
            let p = fdiv(fmul(i as f64,T),RATE as f64);
            fadd(fmul(a1,fmul(p,f1).sin()),fmul(a2,fmul(p,f2).sin()))
        }).collect()
    };
    let signed = |s: &[f64], wanted: f64| -> Result<Estimate,&'static str> {
        if let Reading::Measured(e) = measure(s, &|| Ok(()))? {
            if cents_ratio(e.hz,wanted).abs() < 5.0 { return Ok(e); }
        }
        Err("sample root synthetic mismatch")
    };
    let octave = signed(&note(523.25113,0.0,0.44,0.0),523.25113)?;
    assert!(octave.nearest_midi == 72 && (offset_cents(&octave,60) - 1200.0).abs() < 5.0);
    let _ = signed(&note(55.0,165.0,0.17,0.55),55.0)?;
    let _ = signed(&note(233.0,466.0,0.14,0.60),233.0)?;
    let below = note(105.0,0.0,0.4,0.0);

    // Verify the cancellation callback is also reached within one lag scan,
    // not merely once at entry, and its exact error propagates to the host.
    let checks = std::cell::Cell::new(0u8);
    let cancelled = measure(&below, &|| {
        checks.set(checks.get() + 1);
        if checks.get() == 4 { Err("sample root test cancelled") } else { Ok(()) }
    });
    assert!(matches!(cancelled, Err("sample root test cancelled")) && checks.get() == 4);
    assert!(matches!(measure(&below[..1000], &|| Ok(()))?,Reading::Ambiguous("too_short")));
    assert!(matches!(measure(&vec![0.0; RATE as usize], &|| Ok(()))?,Reading::Ambiguous("silent")));
    assert!(matches!(measure(&vec![0.22; RATE as usize], &|| Ok(()))?,Reading::Ambiguous(_)));
    Ok(())
}
