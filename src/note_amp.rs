// Scoped source proposal only. The host supplies the same percent parser
// and scalar automation compiler as note bend and wet/bus gain; no DSP here.
use crate::effects::{GainPoint, MAX_GAIN_POINTS};

const POS: u64 = 1_000_000;
const UNITY: u32 = 1000;
const MAX_MILLI: u32 = 4000;


pub(crate) struct Authored {
    points: Vec<(usize, u32)>,
    peak_milli: u32,
}


pub(crate) struct Prepared<T> {
    pub(crate) sampler: T,
    hold: usize,
    preroll:usize,
}

impl<T> Prepared<T> {
    pub(crate) fn set_preroll(&mut self,frames:usize) {self.preroll=frames;}
    // Note-off/choke freezes the scalar, not the existing release or PCM phase.
    pub(crate) fn gain_clock(&self, play_frame: usize) -> usize {
        play_frame.saturating_sub(self.preroll).min(self.hold)
    }
}

impl Authored {
    pub(crate) fn read(
        text: &str, position: impl Fn(&str) -> Result<usize, &'static str>,
    ) -> Result<Option<Self>, &'static str> {
        let mut points = Vec::new();
        let mut peak_milli = 0u32;
        let mut active = false;
        for pair in text.split(',') {
            if points.len() >= MAX_GAIN_POINTS { return Err("note amplitude has too many gain points"); }
            let (x, y) = pair.split_once(':').ok_or("note amplitude needs PERCENT:MILLI pairs separated by commas")?;
            let x = position(x).map_err(|_| "note amplitude position must be 0..100 percent with up to four decimals")?;
            if x > POS as usize || points.last().map_or(x != 0, |p: &(usize, u32)| p.0 >= x) {
                return Err("note amplitude positions must start at 0 percent and increase");
            }
            let y = y.parse::<u32>().ok().filter(|v| *v <= MAX_MILLI)
                .ok_or("note amplitude gain must be 0..4000 milli")?;
            peak_milli = peak_milli.max(y);
            active |= y != UNITY;
            points.push((x,y));
        }
        Ok(if active { Some(Self { points, peak_milli }) } else { None })
    }

    pub(crate) fn count(&self) -> usize { self.points.len() }

    pub(crate) fn validate_static_gain(&self, note_gain: i64) -> Result<(), &'static str> {
        // No silently clipping boosted notes, including negative gains. Reuse
        // the maximum supported static note gain; the old mix proof is intact.
        if note_gain.unsigned_abs() > MAX_MILLI as u64 ||
            note_gain.unsigned_abs() * self.peak_milli as u64 > MAX_MILLI as u64 * UNITY as u64 {
            Err("note gain times amplitude exceeds mixer headroom; reduce either control")
        } else { Ok(()) }
    }

    pub(crate) fn prepare<T>(
        &self, authored_hold: usize, effective_hold: usize,
        compile: impl FnOnce(&[GainPoint]) -> Result<T, &'static str>,
    ) -> Result<Prepared<T>, &'static str> {
        if authored_hold == 0 || effective_hold > authored_hold {
            return Err("note amplitude requires a valid authored hold");
        }
        let mut points: Vec<GainPoint> = Vec::with_capacity(self.points.len());
        for &(progress,gain_milli) in &self.points {
            let numerator = (authored_hold as u64).checked_mul(progress as u64)
                .and_then(|v| v.checked_add(POS / 2)).ok_or("note amplitude duration overflow")?;
            let frame = (numerator / POS) as usize;
            if let Some(point) = points.last_mut() {
                if point.frame == frame {
                    // Same later-wins tie as bend. Safe before compilation,
                    // regardless of sample rate, tempo or playback offsets.
                    point.gain_milli = gain_milli;
                    continue;
                }
            }
            points.push(GainPoint { frame, gain_milli });
        }
        // Do not cut points beyond effective_hold: the next future knot
        // supplies the unchanged slope that arrives at a choke.
        Ok(Prepared { sampler: compile(&points)?, hold: effective_hold, preroll:0 })
    }
}
