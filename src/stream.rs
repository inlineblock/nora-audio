// A contiguous render. Time blocks bound resident PCM, not the amount of
// authored music. They never become separate jobs or WAV artifacts.
use crate::{audio, effects, flac, graph, master, preflight, recipe, resample, room, timeline, wave};
use crate::audio::SampleSource;

// Per-job policy. Metadata is budgeted independently of signal length.
// Reserve a KiB per expanded play (layer, name, plan, sorted intervals).
pub(crate) const PLAN_METADATA_BYTES: usize = 16 * 1024 * 1024;
pub(crate) const SCHEDULE_CAPACITY: usize = PLAN_METADATA_BYTES / 1024;
pub(crate) const WORK_UNITS: usize = 8_000_000_000;
pub(crate) const READ_BYTES: usize = 2 * 1024 * 1024 * 1024;
pub(crate) const WINDOW_BYTES: usize = 4 * 1024 * 1024;
pub(crate) const INDEX_BYTES: usize = 16 * 1024 * 1024;
// A 257 x 411 x 8 coefficient bank plus Vec row overhead is under 1 MiB.
pub(crate) const MAX_RATE_BANKS: usize = 8;


pub(crate) struct Prepared {
    pub(crate) source: Option<usize>,
    pub(crate) plan: timeline::Plan,
}

#[derive(Clone, Copy)]
pub(crate) struct Play {
    layer: usize,
    index: usize,
    start: usize,
    end: usize,
}


pub(crate) struct RateCache {
    rates: Vec<resample::Filter>,
}

impl RateCache {
    pub(crate) fn empty()->Self{Self{rates:Vec::new()}}
    pub(crate) fn get(&mut self, from: u32, to: u32, dynamic: bool) -> Result<&resample::Filter, &'static str> {
        let index = match self.rates.iter().position(|f| f.matches_mode(from, to, dynamic)) {
            Some(i) => {
                let prior = self.rates.remove(i);
                self.rates.push(prior);
                self.rates.len() - 1
            },
            None => {
                if self.rates.len() == MAX_RATE_BANKS { let _ = self.rates.remove(0); }
                self.rates.push(resample::prepare_mode(from, to, dynamic)?);
                self.rates.len() - 1
            }
        };
        Ok(&self.rates[index])
    }
}

pub(crate) fn schedule(script:&recipe::Recipe,prepared:&[Prepared],check:&impl Fn()->Result<(),&'static str>) -> Result<Vec<Play>,&'static str> {
    if prepared.len() != script.layers.len() { return Err("invalid stream plan"); }
    let mut play_order = Vec::new();
    for (index, (layer, ready)) in script.layers.iter().zip(prepared.iter()).enumerate() {
        check()?;
        if layer.plays > SCHEDULE_CAPACITY - play_order.len() {
            return Err("stream contains too many scheduled play events");
        }
        for play in 0..layer.plays {
            if play%128==0{check()?;}
            let start = ready.plan.render_start + play * ready.plan.stride;
            play_order.push(Play { layer: index, index: play, start, end: start + ready.plan.play_frames });
        }
    }
    // Count simultaneous contributions rather than events that merely touch
    // a block. End times are exclusive; a new note may reuse a freed voice.
    check()?;
    play_order.sort_by_key(|p| p.start);
    check()?;
    let mut ends: Vec<usize> = play_order.iter().map(|p| p.end).collect();
    ends.sort_unstable();
    check()?;
    let mut expired = 0;
    for (i, play) in play_order.iter().enumerate() {
        if i%128==0{check()?;}
        while expired < ends.len() && ends[expired] <= play.start { expired += 1; }
        if i + 1 - expired > audio::MAX_EVENTS {
            return Err("too many simultaneous voices for Q20 mixer headroom");
        }
    }
    Ok(play_order)
}


pub(crate) enum Source {
    Cached(master::SourceAudio),
    Wave { file: std::fs::File, layout: wave::Layout, version: (u64, i64, i64) },
    Flac { file: std::fs::File, layout: flac::Layout, length: usize,
           version: (u64, i64, i64), index: Option<flac::Index> },
}


pub(crate) fn version(file: &std::fs::File) -> Result<(u64, i64, i64), &'static str> {
    use std::os::unix::fs::MetadataExt;
    let m = file.metadata().map_err(|_| "cannot stat open audio input")?;
    Ok((m.len(), m.mtime(), m.mtime_nsec()))
}


struct Reads {
    budget: usize,
    flac_work: usize,
    cache: flac::Cache,
}

impl Reads {
    
    fn flac_read(
        budget: &mut usize, file: &mut std::fs::File, offset: usize, bytes: &mut [u8],
    ) -> Result<(), &'static str> {
        if bytes.len() > *budget { return Err("stream exceeds compressed audio read budget"); }
        *budget -= bytes.len();
        crate::mcp::read_flac_at(file, offset, bytes)
    }
}

impl Source {
    // Never resolve the pathname again. Reuse the opened file description
    // and visit one live, decoded range, including any filter support.
    
    fn visit<T>(&mut self, id: usize, first: usize, count: usize, state: &mut Reads,
                check: &impl Fn() -> Result<(), &'static str>,
                use_pcm: impl FnOnce(&master::SourceAudio, usize) -> Result<T, &'static str>) -> Result<T, &'static str> {
        match self {
            Source::Cached(clip) => use_pcm(clip, 0),
            Source::Wave { file, layout, .. } => {
                let clip = crate::mcp::read_clip(file, layout, first, count, &mut state.budget, WINDOW_BYTES, false)?;
                use_pcm(&clip, first)
            }
            Source::Flac { file, layout, index, length, .. } => {
                if layout.decoded_bytes(count) > WINDOW_BYTES { return Err("FLAC PCM window exceeds memory budget"); }
                let budget = &mut state.budget;
                let index = index.as_ref().ok_or("missing validated FLAC index")?;
                let clip = index.window(layout, *length, id, first, count, &mut state.cache, &mut state.flac_work, check,
                    |offset, bytes| Reads::flac_read(budget, file, offset, bytes))?;
                use_pcm(&clip, first)
            }
        }
    }
}


pub(crate) fn render(
    script: &recipe::Recipe, ready: preflight::Plan, sources: &mut [Source],
    block: usize, check: impl Fn() -> Result<(), &'static str>,
    mut emit: impl FnMut(&[(i64, i64)]) -> Result<(), &'static str>,
) -> Result<(), &'static str> {
    render_selected(script, ready, sources, block, &[0], check, |_, pcm| emit(pcm))
}


pub(crate) fn render_selected(
    script: &recipe::Recipe, ready: preflight::Plan, sources: &mut [Source],
    block: usize, selected: &[usize], check: impl Fn() -> Result<(), &'static str>,
    mut emit: impl FnMut(usize, &[(i64, i64)]) -> Result<(), &'static str>,
) -> Result<(), &'static str> {
    let mut run = Running::prepare(script, ready, sources, block, selected, &check)?;
    run.advance_to(script.frames, &check, &mut emit)?;
    run.verify_inputs()
}

// Single-owner continuation within an already admitted job. Moving it at a
// successful block boundary carries the original DSP and I/O state: no clocks,
// paths, sources, FX, budget counters, or event order are reconstructed.
// Nothing here serializes or outlives the checked job/session.
struct Running<'a> {
    script: &'a recipe::Recipe,
    sources: &'a mut [Source],
    selected: &'a [usize],
    block: usize,
    prepared: Vec<Prepared>,
    play_order: Vec<Play>,
    active: Vec<usize>,
    at: usize,
    position: usize,
    signal: graph::StreamGraph,
    reads: Reads,
    tables: crate::wavetable_source::Prepared,
    rate_cache: RateCache,
    failed: bool,
    mute: Option<usize>,
}

impl<'a> Running<'a> {
    fn prepare(
        script: &'a recipe::Recipe, mut ready: preflight::Plan, sources: &'a mut [Source],
        block: usize, selected: &'a [usize], check: &impl Fn() -> Result<(), &'static str>,
    ) -> Result<Self, &'static str> {
        if block == 0 || block > effects::MAX_BLOCK_FRAMES || sources.len() != ready.names.len() ||
            selected.is_empty() || selected.iter().any(|i| *i >= script.buses.len()) {
            return Err("invalid stream plan");
        }
        // Header-only preflight retained the opened source version. Decode and
        // prepare each table exactly once after the complete job is accepted.
        let tables=ready.wavetables.prepare(check)?;
        let mut reads = Reads { budget: READ_BYTES, flac_work: flac::STREAM_WORK, cache: flac::Cache::new() };
        // Do not decode if the full session failed metadata-only preflight. Index
        // each source exactly once and charge all CRC reads/prediction to the job.
        for source in sources.iter_mut() {
            if let Source::Flac { file, layout, length, index, version: before } = source {
                let budget = &mut reads.budget;
                *index = Some(flac::Index::build(layout, *length, &mut reads.flac_work, check,
                    |offset, bytes| Reads::flac_read(budget, file, offset, bytes))?);
                if version(file)? != *before { return Err("input FLAC changed while indexing"); }
            }
        }
        let names = &ready.names;
        ready.graph.prepare_stream_rooms(room::MAX_ROOM_WORK, |path, out, remaining| {
            check()?;
            let i = names.iter().position(|name| name.as_str() == path).ok_or("missing room input")?;
            let count = match &sources[i] {
                Source::Cached(clip) => return room::Impulse::from_source(clip, script.rate, out, remaining),
                Source::Wave { layout, .. } => room::impulse_frames(layout.rate, script.rate, layout.frames(), out)?,
                Source::Flac { layout, .. } => room::impulse_frames(layout.rate, script.rate, layout.frames, out)?,
            };
            sources[i].visit(i, 0, count, &mut reads, check, |pcm, _| room::Impulse::from_source(pcm, script.rate, out, remaining))
        })?;
        let signal = graph::StreamGraph::new(ready.graph, block.min(script.frames))?;
        Ok(Self {
            script, sources, selected, block, signal, reads, tables, prepared: ready.prepared,
            play_order: ready.plays, active: Vec::new(), rate_cache: RateCache::empty(),
            at: 0, position: 0, failed: false,
            mute: None,
        })
    }

    fn advance_to(
        &mut self, through: usize, check: &impl Fn() -> Result<(), &'static str>,
        emit: &mut impl FnMut(usize, &[(i64, i64)]) -> Result<(), &'static str>,
    ) -> Result<(), &'static str> {
        if self.failed { return Err("cannot resume an incomplete stream"); }
        if through < self.position || through > self.script.frames ||
            (through != self.script.frames && through % self.block != 0) {
            return Err("continuation requires a canonical stream block boundary");
        }
        // A partial DSP or sink failure invalidates the state; never retry a
        // half-advanced chain, even if the absolute cursor was not incremented.
        self.failed = true;
        let script = self.script;
        let block = self.block;
        let selected = self.selected;
        let sources = &mut *self.sources;
        let prepared = &self.prepared;
        let play_order = &self.play_order;
        let active = &mut self.active;
        let signal = &mut self.signal;
        let reads = &mut self.reads;
        let tables = &self.tables;
        let rate_cache = &mut self.rate_cache;
        let at = &mut self.at;
        let mut position = self.position;
        let mute = self.mute;
        while position < through {
            check()?;
            let frames = block.min(script.frames - position);
            let end = position + frames;
            active.retain(|index: &usize| play_order[*index].end > position);
            while *at < play_order.len() && play_order[*at].start < end {
                active.push(*at);
                *at += 1;
            }
            signal.advance(frames, check, |buses| {
                for index in active.iter() {
                    check()?;
                    let play = &play_order[*index];
                    let ready = &prepared[play.layer];
                    let layer = &script.layers[play.layer];
                    let mix = buses.get_mut(layer.bus).and_then(|b| b.as_mut()).ok_or("missing authored stream bus")?;
                    // schedule() already proved a per-frame contribution bound.
                    audio::reset_mix_layers(mix);
                    let start = play.start.max(position);
                    let cursor = start - play.start;
                    let count = play.end.min(end) - start;
                    let mut placement = timeline::placement(layer, &ready.plan, play.index);
                    placement.start = start - position;
                    if mute == Some(play.layer) { placement.gain = 0; }
                    if let Some(i) = ready.source {
                        if ready.plan.sustain.is_some() {
                            let channels = match &sources[i] {
                                Source::Cached(clip) => clip.channels(),
                                Source::Wave { layout, .. } => layout.channels,
                                Source::Flac { layout, .. } => layout.channels,
                            };
                            let filter = if ready.plan.input_rate != script.rate || ready.plan.bend.is_some() {
                                Some(rate_cache.get(ready.plan.processing_rate(), script.rate, ready.plan.bend.is_some())?)
                            } else { None };
                            timeline::render_sustain(mix, &ready.plan, &placement, channels, filter, cursor, count, check,
                                |first, span, window| sources[i].visit(i, first, span, reads, check,
                                    |pcm, origin| window.add(pcm, origin, first, span, check)))?;
                        } else if let Some(clock) = &ready.plan.bend {
                            let filter = rate_cache.get(clock.max_rate, script.rate, true)?;
                            let (relative, span) = filter.footprint_bend(clock, cursor, count, ready.plan.source_count);
                            sources[i].visit(i, layer.source_in + relative, span, reads, check, |pcm, origin| {
                                resample::segment_bend(mix, pcm, origin, layer.source_in, ready.plan.source_count,
                                    &placement, filter, clock, ready.plan.play_frames, cursor, count, check)
                            })?;
                        } else if ready.plan.input_rate == script.rate {
                            sources[i].visit(i, layer.source_in + cursor, count, reads, check, |pcm, origin| {
                                let channels = pcm.channels() as usize;
                                audio::layer_window_from(mix, ready.plan.play_frames, cursor, count, &placement, check, |offset| {
                                    let at = (layer.source_in + offset - origin) * channels;
                                    let left = pcm.sample_q20(at);
                                    let right = if channels == 1 { left } else { pcm.sample_q20(at + 1) };
                                    (left, right)
                                })
                            })?;
                        } else {
                            let filter = rate_cache.get(ready.plan.input_rate, script.rate, false)?;
                            let (relative, span) = filter.footprint(cursor, count, ready.plan.source_count);
                            sources[i].visit(i, layer.source_in + relative, span, reads, check, |pcm, origin| {
                                resample::segment(mix, pcm, origin, layer.source_in, ready.plan.source_count,
                                    &placement, filter, ready.plan.play_frames, cursor, count, check, |_| {})
                            })?;
                        }
                    } else {
                        let note=layer.note.as_ref().ok_or("missing score note")?;
                        let voice=note.synth.as_ref().ok_or("missing score voice")?;
                        let pcm=timeline::voice_window(note,voice,&ready.plan,tables,rate_cache,
                            script.rate,cursor,count,check)?;
                        audio::layer_window_from(mix, ready.plan.play_frames, cursor, count, &placement, check, |offset| {
                            let value = pcm.sample_q20(offset - cursor);
                            (value, value)
                        })?;
                    }
                }
                Ok(())
            }, |buses, frames| {
                for (sink, bus) in selected.iter().enumerate() {
                    check()?;
                    let mix = buses[*bus].as_ref().ok_or("missing stream tap")?;
                    emit(sink, &audio::mix_frames(mix)[..frames])?;
                }
                Ok(())
            })?;
            position = end;
        }
        self.position = position;
        self.failed = false;
        Ok(())
    }

    fn verify_inputs(&self) -> Result<(), &'static str> {
        if self.failed { return Err("cannot verify an incomplete stream"); }
        self.tables.check_sources()?;
        for source in self.sources.iter() {
            if let Source::Wave { file, version: before, .. } = source {
                if version(file)? != *before { return Err("input WAV changed during render"); }
            }
            if let Source::Flac { file, version: before, .. } = source {
                if version(file)? != *before { return Err("input FLAC changed during render"); }
            }
        }
        Ok(())
    }

    // One ordinary layer only, before it has fed any state. Its schedule and
    // source reads stay present. The owning scoped diagnosis checks identity,
    // protected edits, and whether this output reaches an explicit key.
    fn mute_future_layer(&mut self, index: usize) -> Result<(), &'static str> {
        if self.failed || self.mute.is_some() || self.position >= self.script.frames {
            return Err("continuation is unavailable for a draft");
        }
        let layer = self.script.layers.get(index).ok_or("unknown continuation layer")?;
        if layer.note.is_some() || layer.gain == 0 {
            return Err("diagnosis needs an ordinary nonzero layer");
        }
        let mut exists = false;
        for play in self.play_order.iter().filter(|p| p.layer == index) {
            exists = true;
            if play.start < self.position {
                return Err("draft changes the already-rendered prefix");
            }
        }
        if !exists { return Err("continuation layer never plays"); }
        self.verify_inputs()?;
        self.mute = Some(index);
        Ok(())
    }
}

// Output geometry is distinct from processing geometry. Retain native full
// blocks, including the enclosing right block, even at non-grid endpoints.
pub(crate) struct DiagnosticSpan {
    start:usize,
    end:usize,
    through:usize,
}

impl DiagnosticSpan {
    pub(crate) fn new(script:&recipe::Recipe,start:usize,count:usize,
        prefix_limit:usize,output_limit:usize)->Result<Self,&'static str>{
        if count==0 || count>output_limit {return Err("diagnosis window must be within its ten-second limit");}
        let end=start.checked_add(count).filter(|&n|n<=script.frames)
            .ok_or("diagnosis window lies outside the recipe")?;
        let block=effects::MAX_BLOCK_FRAMES;
        let through=end.checked_add((block-end%block)%block)
            .ok_or("diagnosis block boundary overflow")?.min(script.frames);
        if through>prefix_limit{return Err("diagnosis needs a longer exact prefix than admitted");}
        Ok(Self{start,end,through})
    }

    pub(crate) fn through(&self)->usize{self.through}
}

pub(crate) fn diagnose_range(
    script:&recipe::Recipe,ready:preflight::Plan,sources:&mut[Source],span:&DiagnosticSpan,
    selected:&[usize],mute:Option<usize>,check:&impl Fn()->Result<(),&'static str>,
    mut emit:impl FnMut(usize,usize,&[(i64,i64)])->Result<(),&'static str>,
)->Result<(),&'static str>{
    let mut run=Running::prepare(script,ready,sources,effects::MAX_BLOCK_FRAMES,selected,check)?;
    if let Some(layer)=mute{run.mute_future_layer(layer)?;}
    let mut block_start=0usize;
    run.advance_to(span.through,check,&mut|sink,frames|{
        let block_end=block_start+frames.len();
        let start=span.start.max(block_start);
        let end=span.end.min(block_end);
        if start<end{ emit(sink,start,&frames[start-block_start..end-block_start])?; }
        if sink+1==selected.len(){block_start=block_end;}
        Ok(())
    })?;
    run.verify_inputs()
}


// The existing selftest will compare native output bytes and meters after
// the candidate is compiled. Includes a resampled loop and keyed effect
// that cross several different block boundaries.

pub(crate) fn selftest() -> Result<(), &'static str> {
    use audio::{Audio, OutputChannels};
    use crate::{cli, wave};
    let root = std::path::PathBuf::from(".");
    let text = concat!(
        "mix 48000 20517\n",
        "bus key master\n",
        "bus music master\n",
        "effect key delay 11 43\n",
        "effect music compressor -28 2 140 2000 0 key=key\n",
        "effect master gain 0:1000 8191:711 8192:1230 16411:812\n",
        "effect master limiter -1 1250\n",
        "layer direct.wav 997 402 -250 0:12 out=12000 bus=key\n",
        "layer rate.wav 6863 500 150 0:11 out=3000 plays=3 seam=179 bus=music resample\n",
        "layer direct.wav 6491 -210 740 21:205 out=13900 bus=music\n",
    );
    let script = recipe::parse(text, root.as_path())?;
    let sample = |name: &str, _: usize| -> Result<master::SourceAudio, &'static str> {
        match name {
            "direct.wav" => Ok(master::SourceAudio::Pcm16(Audio { sample_rate: 48000, channels: 2,
                samples: (0i32..28000).map(|v| ((v * 2879) % 12011 - 6005) as i16).collect() })),
            "rate.wav" => Ok(master::SourceAudio::Pcm16(Audio { sample_rate: 44100, channels: 1,
                samples: (0i32..3000).map(|v| ((v * 1709) % 9407 - 4703) as i16).collect() })),
            _ => Err("unknown sample"),
        }
    };
    let prepare = || -> Result<(preflight::Plan, Vec<Source>), &'static str> {
        let mut sources = Vec::new();
        let limits = preflight::Limits { asset_bytes: 65536, job_bytes: 131072, decoded_bytes: 131072 };
        let plan = preflight::prepare(&script, &limits,crate::wavetable_source::Bank::empty(), WORK_UNITS, &||Ok(()), |name, _, _| {
            let pcm = sample(name, 0)?;
            let info = preflight::AssetLayout { rate: pcm.rate(), channels: pcm.channels(), frames: audio::pcm_frames(&pcm)?,
                next_input_bytes: pcm.resident_bytes(), decoded_bytes: pcm.resident_bytes(), window_width: 0, flac_index_bytes: 0 };
            sources.push(Source::Cached(pcm));
            Ok(info)
        }).map_err(|e| e.reason)?;
        Ok((plan, sources))
    };
    let expected_mix = cli::render_recipe(&script, sample, || Ok(()))?;
    for channels in [OutputChannels::Mono, OutputChannels::Stereo] {
        for format in [wave::Format::Pcm16, wave::Format::Pcm24, wave::Format::Float32] {
            let options = cli::ExportOptions { channels, format };
            let (want, _, peak, clipped) = cli::encode_result(&expected_mix, &options)?;
            for block in [67, 4096, effects::MAX_BLOCK_FRAMES] {
                let mut actual = Vec::new();
                let mut encoder = master::StreamEncoder::new(script.rate, script.frames, format, channels, |bytes| {
                    actual.extend_from_slice(bytes);
                    Ok(())
                })?;
                let (plan, mut sources) = prepare()?;
                render(&script, plan, &mut sources, block, || Ok(()), |frames| encoder.push(frames, |bytes| {
                    actual.extend_from_slice(bytes);
                    Ok(())
                }))?;
                encoder.finish(|bytes| { actual.extend_from_slice(bytes); Ok(()) })?;
                let (got_peak, got_clips) = if matches!(format, wave::Format::Pcm16) {
                    (encoder.pcm.peak, encoder.pcm.clipped_samples)
                } else { (encoder.wide.peak_q20_pcm, encoder.wide.clipped_samples) };
                if actual != want || got_peak != peak || got_clips != clipped {
                    return Err("contiguous streaming parity failed");
                }
            }
        }
    }

    let interrupted = std::cell::Cell::new(false);
    let (plan, mut sources) = prepare()?;
    let cancel = render(&script, plan, &mut sources, 4096, || {
        if interrupted.get() { Err("test cancellation") } else { Ok(()) }
    }, |_| { interrupted.set(true); Ok(()) });
    if cancel != Err("test cancellation") { return Err("stream did not stop after first block"); }
    Ok(())
}
