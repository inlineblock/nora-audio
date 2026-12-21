// A sampled sustain has an effectively unbounded source clock, not an
// expanded copy of the recording. Generate only the current FIR window.
use crate::{audio, master};

#[derive(Clone, Copy)]
pub(crate) struct Loop {
    pub(crate) begin: usize,
    pub(crate) end: usize,
    pub(crate) blend: usize,
}

impl Loop {
    pub(crate) fn valid(begin: usize, end: usize, fade: Option<usize>) -> Result<Self, &'static str> {
        if end <= begin || end - begin < 2 { return Err("a sustain loop needs at least two source frames"); }
        let span = end - begin;
        let auto = (span / 4).min(64);
        let blend = fade.unwrap_or(if auto >= 2 { auto } else { 0 });
        if blend == 1 || blend > span / 2 { return Err("loop crossfade must be 0 or 2..half the loop"); }
        Ok(Self { begin, end, blend })
    }

    fn restart(self) -> usize { self.begin + self.blend }

    fn phase(self, at: usize) -> usize {
        if at < self.end { at } else { self.restart() + (at - self.end) % (self.end - self.restart()) }
    }

    // Source intervals are half-open. At most two unblended ranges on
    // opposite sides of a wrap, plus their bounded overlap taps.
    fn ranges(self, first: usize, count: usize) -> Vec<(usize, usize)> {
        let mut ranges = Vec::with_capacity(6);
        let end = first + count;
        let mut at = first;
        if at < self.end && at < end {
            let next = end.min(self.end);
            ranges.push((at, next));
            at = next;
        }
        if at < end {
            let tail = end - at;
            let period = self.end - self.restart();
            if tail >= period {
                ranges.push((self.restart(), self.end));
            } else {
                let phase = self.phase(at);
                let next = (phase + tail).min(self.end);
                ranges.push((phase, next));
                let rest = tail - (next - phase);
                if rest > 0 { ranges.push((self.restart(), self.restart() + rest)); }
            }
        }
        if self.blend != 0 {
            let seam = self.end - self.blend;
            for i in 0..ranges.len() {
                let (lo, hi) = ranges[i];
                if hi > seam {
                    ranges.push((self.begin + lo.max(seam) - seam, self.begin + hi - seam));
                }
            }
        }
        ranges.sort_unstable();
        let mut union: Vec<(usize, usize)> = Vec::with_capacity(ranges.len());
        for (a, b) in ranges {
            if let Some(previous) = union.last_mut() {
                if a <= previous.1 {
                    previous.1 = previous.1.max(b);
                    continue;
                }
            }
            union.push((a, b));
        }
        union
    }
}


pub(crate) struct Window {
    looped: Loop,
    rate: u32,
    channels: u16,
    virtual_first: usize,
    pcm: Vec<i64>,
}

impl Window {
    // File-backed reads and dense render both call this exact builder; each
    // load sees one small contiguous authorized range, possibly split at
    // the seam. There is never a full loop or future-note allocation.
    pub(crate) fn assemble(
        looped: Loop, rate: u32, channels: u16, first: usize, count: usize,
        check: &impl Fn() -> Result<(), &'static str>,
        mut load: impl FnMut(usize, usize, &mut Self) -> Result<(), &'static str>,
    ) -> Result<master::SourceAudio, &'static str> {
        if count == 0 || count > crate::stream::WINDOW_BYTES / (channels as usize * 16) {
            return Err("sustain PCM window exceeds memory budget");
        }
        let mut window = Self { looped, rate, channels, virtual_first: first, pcm: vec![0; count * channels as usize] };
        let ranges = looped.ranges(first, count);
        for (a, b) in ranges {
            check()?;
            load(a, b - a, &mut window)?;
        }
        let divisor = looped.blend.saturating_sub(1).max(1) as i64;
        if divisor > 1 {
            for (i, value) in window.pcm.iter_mut().enumerate() {
                if i & 511 == 0 { check()?; }
                *value = audio::rounded_ratio(*value, divisor);
            }
        }
        Ok(master::pcm24_source_q20(window.rate, window.channels, window.pcm))
    }

    pub(crate) fn add(
        &mut self, source: &impl audio::SampleSource, origin: usize, first: usize, count: usize,
        check: &impl Fn() -> Result<(), &'static str>,
    ) -> Result<(), &'static str> {
        if first < origin || source.channels() != self.channels { return Err("invalid sustain source window"); }
        audio::check_range(source, first - origin, count)?;
        let past = first + count;
        let blend = self.looped.blend;
        let seam = self.looped.end - blend;
        let divisor = blend.saturating_sub(1).max(1) as i64;
        let channels = self.channels as usize;
        for (i, outs) in self.pcm.chunks_exact_mut(channels).enumerate() {
            if i & 511 == 0 { check()?; }
            let a = self.looped.phase(self.virtual_first + i);
            let t = if a >= seam { (a - seam) as i64 } else { 0 };
            if a >= first && a < past {
                let start = (a - origin) * channels;
                for (ch, value) in outs.iter_mut().enumerate() {
                    *value += source.sample_q20(start + ch) * (divisor - t);
                }
            }
            if t != 0 {
                let b = self.looped.begin + (a - seam);
                if b >= first && b < past {
                    let start = (b - origin) * channels;
                    for (ch, value) in outs.iter_mut().enumerate() { *value += source.sample_q20(start + ch) * t; }
                }
            }
        }
        Ok(())
    }
}

