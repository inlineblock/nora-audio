// Read only supported input layout metadata. Actual rendering remains the authority on
// sample validity, effect headroom and room processor admission.
use crate::{cli, flac, graph, master, recipe, room, routing, stream, timeline, wave};
use recipe::Diagnostic;
pub(crate) const SOURCE_SLOTS:usize=1024*1024/512;


pub(crate) struct Limits {
    pub asset_bytes: usize,
    pub job_bytes: usize,
    pub decoded_bytes: usize,
}


pub(crate) struct Work {
    pub assets: usize,
    pub input_bytes: usize,
    pub decoded_bytes: usize,
    pub flac_index_bytes: usize,
    pub flac_initial_work_upper: usize,
    pub frame_visits: usize,
    pub filter_units: usize,
    pub synth_units: usize,
    pub voice_bytes_peak: usize,
    pub bus_units: usize,
    pub weighted_units: usize,
    pub bus_bytes_upper: usize,
    pub room_effects: usize,
}


pub(crate) struct AssetLayout {
    pub rate: u32,
    pub channels: u16,
    pub frames: usize,
    pub window_width: usize,
    pub next_input_bytes: usize,
    pub decoded_bytes: usize,
    pub flac_index_bytes: usize,
}

impl AssetLayout {
    pub(crate) fn wav(layout: &wave::Layout) -> Self {
        // Headers and tiny samples stay cheap. Larger recordings never
        // allocate a full second copy, regardless of timeline length.
        let window = layout.sample_bytes > 64 * 1024;
        Self { rate: layout.rate, channels: layout.channels, frames: layout.frames(),
            window_width: if window { layout.frame_bytes() } else { 0 },
            next_input_bytes: if window { 0 } else { layout.sample_bytes },
            flac_index_bytes: 0,
            decoded_bytes: if window { 0 } else { master::decoded_bytes(layout.sample_bytes, &layout.format) } }
    }

    pub(crate) fn flac(layout: &flac::Layout, length: usize) -> Self {
        Self { rate: layout.rate, channels: layout.channels, frames: layout.frames,
            window_width: layout.decoded_bytes(1), next_input_bytes: length, decoded_bytes: 0,
            flac_index_bytes: layout.index_bytes() }
    }
}


struct Headers {
    table_slots:usize,
    indices: std::collections::BTreeMap<String, usize>,
    sources: Vec<(String, AssetLayout)>,
    input_bytes: usize,
    decoded_bytes: usize,
}

impl Headers {
    fn resolve(
        &mut self, name: &str, limits: &Limits,
        read: &mut impl FnMut(&str, &mut usize, usize) -> Result<AssetLayout, &'static str>,
    ) -> Result<usize, &'static str> {
        if let Some(&index) = self.indices.get(name) { return Ok(index); }
        let index = self.sources.len();
        if index >= SOURCE_SLOTS - self.table_slots { return Err("source table exceeds metadata memory budget"); }
        let limit = limits.asset_bytes.min(limits.job_bytes - self.input_bytes);
        let mut left = limit;
        let layout = read(name, &mut left, limits.decoded_bytes - self.decoded_bytes)?;
        if layout.next_input_bytes > left { return Err("asset or cumulative job input exceeds byte limit"); }
        let decoded = layout.decoded_bytes;
        if decoded > limits.decoded_bytes - self.decoded_bytes {
            return Err("session decoded PCM byte limit exceeded");
        }
        self.input_bytes += limit - left + layout.next_input_bytes;
        self.decoded_bytes += decoded;
        self.indices.insert(name.to_string(), index);
        self.sources.push((name.to_string(), layout));
        Ok(index)
    }
}


pub(crate) struct Plan {
    pub(crate) wavetables:crate::wavetable_source::Bank,
    pub(crate) graph: graph::Plan,
    pub(crate) work: Work,
    pub(crate) names: Vec<String>,
    pub(crate) prepared: Vec<stream::Prepared>,
    pub(crate) plays: Vec<stream::Play>,
}

// One admission plan for header-only inspection and actual rendering.
pub(crate) fn prepare(
    script: &recipe::Recipe, limits: &Limits,wavetables:crate::wavetable_source::Bank,
    job_limit:usize, check:&impl Fn()->Result<(),&'static str>,
    mut read: impl FnMut(&str, &mut usize, usize) -> Result<AssetLayout, &'static str>,
) -> Result<Plan, Diagnostic> {
    check().map_err(|reason| Diagnostic::new(0,"work",reason))?;
    let graph = graph::stream_plan(script,job_limit,check).map_err(|reason| Diagnostic::new(0, "graph", reason))?;
    let cost=wavetables.cost;
    let mut headers = Headers { indices: std::collections::BTreeMap::new(), sources: Vec::new(),
        input_bytes:cost.input,decoded_bytes:cost.resident,table_slots:cost.files };
    let mut room_effects = 0;
    let block = script.frames.min(crate::effects::MAX_BLOCK_FRAMES);
    let mut window_bytes = 0usize;
    let mut window_peak = 0usize;
    let mut prepared = Vec::with_capacity(script.layers.len());
    let mut rates = std::collections::BTreeSet::new();
    let mut extra_setup = 0usize;
    // Match render admission order: reverb inputs reserve space before clip inputs.
    for bus in &script.buses {
        check().map_err(|reason|Diagnostic::new(0,"reverb",reason))?;
        for effect in &bus.effects {
            if let routing::EffectSpec::Room(spec) = effect {
                room_effects += 1;
                if let room::Spec::Reverb { path, out, .. } = spec {
                    let index = headers.resolve(path, limits, &mut read)
                        .map_err(|reason| Diagnostic::new(0, "reverb asset", reason))?;
                    let layout = &headers.sources[index].1;
                    let taps = room::impulse_frames(layout.rate, script.rate, layout.frames, *out)
                        .map_err(|reason| Diagnostic::new(0, "reverb", reason))?;
                    if layout.window_width > 0 {
                        window_bytes += taps * layout.window_width;
                        window_peak = window_peak.max(taps * layout.channels as usize * 8);
                    }
                }
            }
        }
    }

    let mut frame_visits = script.frames;
    let mut filter_units = 0;
    let mut synth_units = cost.work;
    let mut amp_units = 0;
    let mut voice_bytes_peak = 0;
    for layer in &script.layers {
        check().map_err(|reason| Diagnostic::layer(layer.line,reason))?;
        if let Some(voice) = layer.note.as_ref().and_then(|note| note.synth.as_ref()) {
            let plan = timeline::voice_shape(script,layer,voice,&wavetables,None)
                .map_err(|reason| Diagnostic::layer(layer.line, reason))?;
            synth_units += timeline::voice_work(voice,script.rate,&plan)
                .map_err(|reason| Diagnostic::layer(layer.line, reason))?;
            filter_units+=timeline::voice_filter_work(&plan);
            let grain_mem=plan.granular.as_ref().map_or(0,|g|g.edit.bound.live_pcm_bytes_upper);
            voice_bytes_peak = voice_bytes_peak.max(plan.play_frames.min(block) * 8+grain_mem);
            if let Some(grain)=&plan.granular {
                if grain.filter_setup>0 {
                    rates.insert((grain.peak as usize,plan.synth_bend.is_some()));
                    extra_setup+=grain.filter_setup*((plan.play_frames+block-1)/block);
                }
            }
            frame_visits += plan.play_frames;
            if plan.amp.is_some() { amp_units += plan.play_frames * 4; }
            prepared.push(stream::Prepared { source: None, plan });
            continue;
        }
        let index = headers.resolve(&layer.path, limits, &mut read).map_err(|reason| {
            let diagnostic=Diagnostic::new(layer.line, "asset", reason);
            if reason=="cannot read asset" { diagnostic.with_scoped_audio(&layer.path) }
            else { diagnostic }
        })?;
        let layout = &headers.sources[index].1;
        let plan = timeline::plan_shape(script, layout.frames, layout.rate, layer)
            .map_err(|reason| Diagnostic::layer(layer.line, reason))?;
        let frames = plan.play_frames * layer.plays;
        frame_visits += frames;
        if plan.amp.is_some() { amp_units += frames * 4; }
        filter_units += if let Some(clock) = &plan.bend {
            crate::pitch::work(clock, frames, layout.channels, script.rate, layer.plays)
        } else { cli::filter_work(plan.input_rate, layout.channels, script.rate, frames, layer.plays) };
        let looped = plan.sustain.is_some();
        let window_block = if looped { block.min(timeline::SUSTAIN_CHUNK) } else { block };
        let mut read_frames = frames;
        let mut peak_frames = plan.play_frames.min(window_block);
        if plan.input_rate != script.rate || plan.bend.is_some() {
            let input = plan.processing_rate() as usize;
            let output = script.rate as usize;
            // A play can start on a block's last frame. Include its boundary
            // reads and a conservative halo on both sides of each window.
            let parts = if looped {
                (plan.play_frames + window_block - 2) / window_block + (plan.play_frames + block - 2) / block + 1
            } else { (plan.play_frames + block - 2) / block + 1 };
            let halo = 2 * ((18 * input.max(output) + output - 1) / output) + 1;
            read_frames = (plan.play_frames * input / output + halo * parts) * layer.plays;
            peak_frames = (peak_frames * input / output + halo).min(plan.source_count);
            rates.insert((input, plan.bend.is_some()));
            let new_banks = (parts - 1) * layer.plays;
            extra_setup += if let Some(clock) = &plan.bend {
                crate::pitch::work(clock, 0, layout.channels, script.rate, new_banks)
            } else { cli::filter_work(plan.input_rate, layout.channels, script.rate, 0, new_banks) };
        }
        if looped {
            filter_units += read_frames * layout.channels as usize * 16;
            // One virtual signal plus at most two source reads' worth
            // of frames (wrapped period and its crossfade) per window.
            window_peak = window_peak.max(peak_frames * layout.channels as usize * 24);
        }
        if layout.window_width > 0 {
            window_bytes += read_frames * layout.window_width * if looped { 2 } else { 1 };
            window_peak = window_peak.max(peak_frames * layout.channels as usize * 8);
        }
        prepared.push(stream::Prepared { source: Some(index), plan });
    }
    // If a bank might fall out of cache, reserve reconstruction per window.
    if rates.len() > stream::MAX_RATE_BANKS { filter_units += extra_setup; }
    let over=||Diagnostic::new(0, "work", "render exceeds weighted processing budget");
    let weighted_units=graph.frame_work.checked_add(frame_visits.checked_mul(4).ok_or_else(over)?)
        .and_then(|n|n.checked_add(filter_units))
        .and_then(|n|synth_units.checked_mul(4).and_then(|s|n.checked_add(s)))
        .and_then(|n|n.checked_add(amp_units)).ok_or_else(over)?;
    if weighted_units > job_limit {
        return Err(Diagnostic::new(0, "work", "render exceeds weighted processing budget"));
    }
    if window_bytes > stream::READ_BYTES || window_peak > stream::WINDOW_BYTES {
        return Err(Diagnostic::new(0, "input", "stream exceeds input window budget"));
    }
    let mut flac_index_bytes = 0usize;
    let mut flac_initial_work_upper = 0usize;
    for (_, source) in &headers.sources {
        if source.flac_index_bytes > 0 {
            // FLAC LPC order is at most 32. Reserve enough to establish
            // all indexes without inspecting the frame payload in preflight.
            flac_index_bytes += source.flac_index_bytes;
            flac_initial_work_upper += source.frames * source.channels as usize * 33;
        }
    }
    if flac_index_bytes > stream::INDEX_BYTES || flac_initial_work_upper > flac::STREAM_WORK {
        return Err(Diagnostic::new(0, "input", "stream exceeds FLAC index or processing budget"));
    }
    let flac_fixed = if flac_index_bytes > 0 { flac::CACHE_BYTES + flac::SCRATCH_BYTES } else { 0 };
    let plays = stream::schedule(script,&prepared,check).map_err(|reason| Diagnostic::new(0, "schedule", reason))?;
    let work = Work {
        assets: headers.sources.len()+cost.files, input_bytes: headers.input_bytes + window_bytes,
        decoded_bytes: headers.decoded_bytes + window_peak + flac_fixed,
        flac_index_bytes, flac_initial_work_upper,
        frame_visits, filter_units, synth_units, voice_bytes_peak, bus_units: graph.frame_work, weighted_units,
        bus_bytes_upper: block * script.buses.len() * 16, room_effects,
    };
    check().map_err(|reason|Diagnostic::new(0,"work",reason))?;
    let names = headers.sources.into_iter().map(|(name, _)| name).collect();
    Ok(Plan { work, graph, names, prepared, plays,wavetables })
}
