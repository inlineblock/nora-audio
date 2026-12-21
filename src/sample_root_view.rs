// Source-only bridge to the established Nora PCM and sinc processing path.
// Call after authorization/window reading. This does not read files, fold
// stereo, change pitch, mutate instruments, or add a second resampler.
use crate::audio::{self, Placement, SampleSource};
use crate::effects::channel_input;
use crate::mcp::{self, Json};
use crate::{resample, sample_root};

struct Mono<'a, T> {
    source: &'a T,
    channel: usize,
    frames: usize,
}

impl<T: SampleSource> SampleSource for Mono<'_, T> {
    fn rate(&self) -> u32 { self.source.rate() }
    fn channels(&self) -> u16 { 1 }
    fn sample_count(&self) -> usize { self.frames }
    fn sample_q20(&self, index: usize) -> i64 {
        self.source.sample_q20(index * self.source.channels() as usize + self.channel)
    }
    fn pcm16(&self) -> Option<&[i16]> {
        if self.source.channels() != 1 { return None; }
        self.source.pcm16().and_then(|samples| samples.get(..self.frames))
    }
}

// The host keeps its original full integrity check for FLAC. This cap limits
// the decoded window used for analysis, not accepted source file length.
// The explicit channel prevents a phase-opposed stereo pair canceling.
pub(crate) fn measure_source(source: &impl SampleSource, channel: usize,
                             check: &impl Fn() -> Result<(), &'static str>) -> Result<sample_root::Reading, &'static str> {
    check()?;
    let rate = source.rate();
    let available = audio::pcm_frames(source)?;
    if channel >= source.channels() as usize { return Err("sample root channel is not present"); }
    let limit = source_frame_limit(rate);
    let source_frames = available.min(limit);
    if source_frames == 0 { return Ok(sample_root::Reading::Ambiguous("too_short")); }
    let taken = Mono { source, channel, frames: source_frames };
    let count = resample::convert_count(source_frames, rate, sample_root::RATE)?.min(sample_root::MAX_INPUT);
    let mut normalized = Vec::with_capacity(count);
    if rate == sample_root::RATE {
        for index in 0..count {
            if index % 256 == 0 { check()?; }
            normalized.push(channel_input(taken.sample_q20(index)));
        }
    } else {
        let filter = resample::prepare(rate, sample_root::RATE)?;
        let mut scratch = audio::mixer(sample_root::RATE, count)?;
        let placement = Placement { start: 0, gain: 1000, pan: 0, fade_in: 0, fade_out: 0, amp: None };
        // The existing observer is before placement, envelope, gain, pan
        // and integer output rounding. No audio output or unbounded buffer.
        resample::layer_prepared_checked(&mut scratch, &taken, 0, source_frames,
            &placement, &filter, count, check, |(left, _)| normalized.push(channel_input(left)))?;
    }
    sample_root::measure(&normalized, check)
}

pub(crate) fn source_frame_limit(rate: u32) -> usize { (rate as usize * 7 + 4) / 5 }

pub(crate) struct Request {
    channel: usize,
    unpitched: bool,
    declared: Option<u8>,
}

impl Request {
    pub(crate) fn parse(data: &Json) -> Result<Self, &'static str> {
        if !data.only(&["kind", "channel", "declared_midi"]) {
            return Err("pitch needs kind, channel or declared_midi");
        }
        let unpitched = match data.get("kind") {
            None => false,
            Some(_) => match data.field("kind") {
                Some("pitched") => false,
                Some("unpitched") => true,
                _ => return Err("pitch kind must be pitched or unpitched"),
            },
        };
        let channel = if data.get("channel").is_some() {
            data.frame("channel").filter(|n| *n <= 1).ok_or("pitch channel must be 0 or 1")?
        } else { 0 };
        let declared = if data.get("declared_midi").is_some() {
            Some(data.frame("declared_midi").filter(|n| *n <= 127).ok_or("declared MIDI must be 0..127")? as u8)
        } else { None };
        Ok(Self { channel, unpitched, declared })
    }

    pub(crate) fn report(&self, source: &impl SampleSource, start: usize, check: &impl Fn() -> Result<(), &'static str>) -> Result<String, &'static str> {
        check()?;
        if self.channel >= source.channels() as usize { return Err("sample root channel is not present"); }
        let frames = audio::pcm_frames(source)?;
        let measured = if self.unpitched {
            format!("\"status\":\"exempt_unpitched\"")
        } else {
            match measure_source(source, self.channel, check)? {
                sample_root::Reading::Ambiguous(reason) => format!("\"status\":\"ambiguous\",\"reason\":{},\"hint\":\"Try a sustained single-note window.\"", mcp::quoted(reason)),
                sample_root::Reading::Measured(est) => {
                    let suffix = if let Some(declared) = self.declared {
                        let cents = sample_root::offset_cents(&est, declared);
                        let nearest_octave = (cents / 1200.0).round();
                        let comparison = if cents.abs() <= 55.0 { "within_tolerance" }
                            else if nearest_octave != 0.0 && (cents - nearest_octave * 1200.0).abs() <= 55.0 { "octave_mismatch" }
                            else { "pitch_mismatch" };
                        format!(",\"declared_midi\":{},\"offset_cents\":{:.1},\"comparison\":{}",declared,cents,mcp::quoted(comparison))
                    } else { String::new() };
                    format!("\"status\":\"measured\",\"hz\":{:.3},\"nearest_midi\":{},\"periodicity\":{:.3},\"spread_cents\":{:.1},\"evidence_windows\":{},\"periodic_windows\":{}{}",
                        est.hz,est.nearest_midi,est.periodicity,est.spread_cents,est.evidence_windows,est.periodic_windows,suffix)
                }
            }
        };
        Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"Read sample pitch in structuredContent.\"}}],\"structuredContent\":{{\"pitch\":{{{},\"channel\":{},\"sample_rate\":{},\"start_frame\":{},\"frames\":{}}}}},\"isError\":false}}",
            measured,self.channel,source.rate(),start,frames))
    }
}

pub(crate) fn selftest() -> Result<(), &'static str> {
    let mut frames = Vec::with_capacity(88_200);
    for i in 0..44_100u32 {
        for hz in [440u32,660u32] {
            let phase = (i * hz) % 44_100;
            let signed = ((phase.min(44_100-phase) * 2) as i32 - 22_050) / 2;
            frames.push(signed as i16);
        }
    }
    let source = audio::Audio { sample_rate: 44_100, channels: 2, samples: frames };
    for (channel,expected_key) in [(0,69),(1,76)] {
        let found = measure_source(&source,channel,&|| Ok(()))?;
        if let sample_root::Reading::Measured(e) = found {
            assert!(e.nearest_midi == expected_key && e.evidence_windows >= 2);
        } else { return Err("selected source channel test is not sufficiently periodic"); }
    }
    assert!(measure_source(&source,2,&|| Ok(())).is_err());
    Ok(())
}
