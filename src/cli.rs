use crate::{audio, flac, graph, master, recipe, resample, wave};
use crate::audio::{OutputChannels, SampleSource};
use std::path::Path;

pub(crate) const SPEC: &str = "nora 0.1.0-dev\nRecorded transitions: .nori row transition FROM TO FILE RATE IN ARRIVAL OUT; use transition INSTRUMENT FROM TO ARRIVAL GAIN PAN FADE bus=BUS on the existing clip path.\nPost-rack sends: send SOURCE RETURN GAIN_MILLI [curve=NAME].\nLibrary transform_events: .norn + current revision, ordered quantize/shape/humanize/arp ops, optional tick bounds and keys. See docs/library.md.\nnora spec | version | inspect INPUT | eval RECIPE --out FILE.wav [--format pcm16|pcm24|float32] [--channels 1|2] | mcp --assets DIR --outputs DIR [--writable-assets] | library --assets DIR --outputs DIR [--writable-assets] JSON | selftest\nScoped media: nora stems|meters|preview --assets DIR --outputs DIR JSON (one native tool result; see docs/cli-media.md).\nRecipe: mix RATE FRAMES; cue NAME FRAME; layer PATH START|@NAME GAIN_MILLI PAN_MILLI FADE|FADE_IN:FADE_OUT [in=N] [out=N] [plays=N] [seam=N] [xfade=N] [anchor=SOURCE_FRAME[:SOURCE_RATE]] [protect=PRE:POST] [bus=NAME] [resample] (one per line). An anchored layer places the named source frame at START|@NAME (source rate defaults to mix rate); protect keeps a half-open mix-frame span around the hit out of the layer fades/crossfades.\nInstruments: instrument NAME FILE.nori; note NAME START|@NAME MIDI VELOCITY [gain=N] [pan=N] [duration=N] [bus=NAME]. Instrument file: instrument 1 [dynamics=linear|recorded]; zone KEY_MIN KEY_MAX ROOT VELOCITY_MIN VELOCITY_MAX FILE [gain=N] [release=N] [choke=N]. Repeat a zone to alternate takes. Add anchor=SOURCE_FRAME to a recorded take to align its marked sound with the note while preserving its lead-in. For a sustained take, add loop=START:END[:CROSSFADE] using source frames (END exclusive); duration is the hold, then release=N fades for N mix frames. Recorded and synthesized notes accept bend=0:0,50:200,100:0 (percent of held duration:cents), including reusable pattern notes. Use scoped basenames together in one directory.\nSound generators: instrument 1; voice pluck|sub [low=MIDI] [high=MIDI] [attack_ms=N] [decay_ms=N] [release_ms=N] [brightness=0..1000] [variation=0..1000] [seed=N]. Held additive: voice harmonic partials=1:1000,2:260,3:120 [sustain_milli=N] plus envelope/seed/key options. A held note releases after duration. FM uses voice fm ratio_milli=1500 index_milli=1200 with the same note clock and envelope. No recordings needed. Wavetable uses voice wavetable table=FILE.wav cycle=FRAMES morph=START:END; mono phase-aligned cycles, 0..1000 positions. Pitched granular uses voice granular source=FILE.wav root=MIDI [in=SOURCE_FRAME] [out=SOURCE_FRAME] [grain_ms=N] [hop_ms=N] [scan_milli=SIGNED] [scatter_ms=N]; mono, signed scan independent of pitch.\nPatterns: pattern INSTRUMENT FILE.norn START|@NAME BPM [bus=NAME]. File: pattern 1 TICKS_PER_BEAT; note TICK MIDI VELOCITY DURATION_TICKS. Song clock: clock TICKS_PER_QUARTER; tempo TICK BPM|Nus (first tick 0, sorted before placement); pattern INSTRUMENT FILE.norn tick=N [bus=NAME]; cue NAME tick=N.\nLibrary: list, inspect, get; opt in to create, replace, delete, export, import. Pack: pack 1 NAME X.Y.Z; one KIND FILE per line, plus LICENSE ORIGIN for each recording.\nRouting: bus NAME OUTPUT_BUS; default layer output is master.\nCurves: curve NAME FRAME:MILLI... or curve NAME unit=tick TICK:MILLI... after clock and full tempo map; anchors convert once, then interpolate in mix frames.\nEffect presets: effect BUS preset FILE.nore [NAME=VALUE ...]. File: effect 1; macro NAME DEFAULT MIN MAX; 1..16 stages without effect BUS prefix, e.g. eq 1200 1 $boost. Numeric macros and required curve_macro NAME controls; bind a previously defined recipe curve when using a rack, for example motion=Entrance.\nEffects: effect BUS lowpass HZ Q [HIGH_HZ cutoff_curve=NAME]; highpass HZ Q; eq HZ Q DB; drive BOOST_DB(0..48) TRIM_DB(-48..0) WET_MILLI(0..1000); gain FRAME:MILLI ...; width MILLI|curve=NAME; compressor DBFS RATIO ATTACK_FRAMES RELEASE_FRAMES MAKEUP_DB [key=BUS]; gate OPEN_DBFS CLOSE_DBFS ATTACK_FRAMES HOLD_FRAMES RELEASE_FRAMES FLOOR_MILLI [key=BUS]; limiter DBFS RELEASE_FRAMES; reverb ASSET DRY WET [out=IR_FRAMES]; delay LEFT_FRAMES RIGHT_FRAMES; moddelay CENTER_US DEPTH_US RATE_MHZ FEEDBACK_MILLI WET_MILLI SPREAD_DEG [wet_curve=NAME]; phaser LOW_HZ HIGH_HZ RATE_MHZ WET_MILLI SPREAD_DEG [wet_curve=NAME]; spatial PAN DISTANCE_M [propagation].\nHalf-open in/out ranges use source frames; other times use mix frames unless explicitly in ticks. Layer gain is -4000..4000; negative gain inverts polarity.\nCLI sources: PCM16/PCM24/Float32 WAV or native 16/24-bit FLAC, mono/stereo; opt-in conversion; exports default to stereo PCM16; mono folds the exact L/R midpoint at export. MCP accepts scoped WAV/FLAC inputs with bounded reads; audition derivatives are PCM16. Paths relative to working directory, no whitespace.\n";


fn say(text: &str) {
    if std::io::Write::write_all(&mut std::io::stdout(), text.as_bytes()).is_err() {
        std::process::exit(1);
    }
}

pub(crate) fn stats_json(audio: &audio::Audio, stats: &audio::Stats, preclip: bool) -> String {
    let mut result = String::new();
    let _ = std::fmt::Write::write_fmt(&mut result, format_args!(
        "{{\"ok\":true,\"rate\":{},\"channels\":{},\"frames\":{},\"peak_pcm\":{},\"{}\":{},\"sum_squares\":{},\"preclip_peak\":{}}}\n",
        audio.sample_rate, audio.channels, stats.frames, stats.peak,
        if preclip { "clipped_samples" } else { "rail_hits" }, stats.clipped_samples, stats.sum_squares, if preclip { "true" } else { "false" }
    ));
    result
}

const CLI_WAV_CONTAINER_BYTES: usize = 512 * 1024 * 1024;


fn open_local(path: &str, follow_symlinks: bool) -> Result<crate::stream_io::Opened, &'static str> {
    use std::io::Read;
    use std::os::unix::fs::OpenOptionsExt;
    // Trusted CLI paths keep the original local working directory, explicit
    // absolute input, and magic detection, but not special files or streams.
    let mut file = std::fs::OpenOptions::new().read(true).custom_flags(crate::file_open::read_flags(follow_symlinks)?)
        .open(path).map_err(|_| if path.ends_with(".flac") { "cannot read FLAC input" } else { "cannot read WAV input" })?;
    let size = file.metadata().map_err(|_| "cannot read audio input metadata")?;
    if !size.file_type().is_file() || size.len() < 4 { return Err("expected a regular audio input file"); }
    let mut magic = [0u8; 4];
    file.read_exact(&mut magic).map_err(|_| "cannot read audio input signature")?;
    let flac = &magic == b"fLaC";
    if !flac && &magic != b"RIFF" { return Err("expected native FLAC or WAV (Ogg is not supported)"); }
    let cap = if flac { crate::flac::MAX_INPUT } else { CLI_WAV_CONTAINER_BYTES };
    if size.len() > cap as u64 { return Err("audio input exceeds container byte limit"); }
    Ok(crate::stream_io::Opened { file, length: size.len() as usize, flac })
}


fn load(path: &str, follow_symlinks: bool) -> Result<master::SourceAudio, &'static str> {
    let crate::stream_io::Opened { mut file, length, flac: is_flac } = open_local(path, follow_symlinks)?;
    let mut bytes = Vec::new();
    bytes.resize(length, 0u8);
    let mut budget = length;
    crate::stream_io::read_at(&mut file, 0, &mut bytes, &mut budget)?;
    if is_flac { flac::decode(&bytes, MAX_DECODED_BYTES) } else { master::decode(&bytes) }
}

// A session belongs to one authorized request, including its variants. The
// loader and source table have the same lifetime; names never escape this
// scope. A new request must reopen the input even if its name did not change.
const MAX_DECODED_BYTES: usize = 48 * 1024 * 1024;
pub(crate) const MAX_FRAME_VISITS: usize = 64_000_000;
pub(crate) const MAX_FILTER_WORK: usize = 2_000_000_000;
const MAX_VARIANTS: usize = 32;


pub(crate) struct RenderSession<L> {
    loader: L,
    sources: Vec<(String, master::SourceAudio)>,
    conversions: crate::conversion::Cache,
    decoded_bytes: usize,
    hits: usize,
    variants_left: usize,
    frames_left: usize,
    filter_work_left: usize,
    bus_work_left: usize,
    room_work_left: usize,
    synth_work_left: usize,
    wavetables:crate::wavetable_source::Prepared,
    wave_scope:Option<std::path::PathBuf>,
}

// Up to 128 sources, usually fewer than a dozen. Keep one compact table;
// paths are compared only during preparation, never in the sample loop.
fn source_index<S>(sources: &[(String, S)], name: &str) -> Option<usize> {
    for (index, (path, _)) in sources.iter().enumerate() {
        if path.as_str() == name { return Some(index); }
    }
    None
}

// Rate, frame, channel and play limits are validated by timeline::plan.
// Charge every play, including overlap frames, even when its PCM is cached.
pub(crate) fn filter_work(rate: u32, channels: u16, out_rate: u32, frames: usize, plays: usize) -> usize {
    if rate == out_rate { return 0; }
    let input = rate as usize;
    let output = out_rate as usize;
    // 18 conservatively bounds 16 / 0.94 in the resampler's sinc radius.
    // Up to 257 phases are built per play; weight setup also costs work.
    let radius = (18 * input.max(output) + output - 1) / output;
    let taps = 2 * radius + 1;
    taps * (frames * channels as usize + 257 * 16 * plays)
}

impl<L: FnMut(&str, usize) -> Result<master::SourceAudio, &'static str>> RenderSession<L> {
    pub(crate) fn new(loader: L) -> Self {
        Self {
            loader, sources: Vec::new(), decoded_bytes: 0, hits: 0,
            conversions: crate::conversion::Cache::new(),
            variants_left: MAX_VARIANTS, frames_left: MAX_FRAME_VISITS,
            filter_work_left: MAX_FILTER_WORK,
            bus_work_left: graph::MAX_BUS_WORK,
            room_work_left: crate::room::MAX_ROOM_WORK,
            synth_work_left: crate::voice::MAX_WORK,
            wavetables:crate::wavetable_source::Prepared::empty(),
            wave_scope:None,
        }
    }

    pub(crate) fn decoded_count(&self) -> usize { self.sources.len() }
    pub(crate) fn decoded_bytes(&self) -> usize { self.decoded_bytes }
    pub(crate) fn cache_hits(&self) -> usize { self.hits }

    
    fn resolve(&mut self, path: &str, table_reserve:usize) -> Result<usize, &'static str> {
        if let Some(index) = source_index(&self.sources, path) {
            self.hits += 1;
            return Ok(index);
        }
        let index = self.sources.len();
        if index >= audio::MAX_LAYERS { return Err("session source count limit exceeded"); }
        let remaining = MAX_DECODED_BYTES - self.decoded_bytes - table_reserve;
        let source = (self.loader)(path, remaining)?;
        let resident = source.resident_bytes();
        if resident > remaining {
            return Err("session decoded PCM byte limit exceeded");
        }
        self.decoded_bytes += resident;
        self.sources.push((path.to_string(), source));
        Ok(index)
    }

    
    pub(crate) fn render(
        &mut self, script: &recipe::Recipe,assets:&Path,
        input:&std::cell::Cell<usize>,check: impl Fn() -> Result<(), &'static str>,
    ) -> Result<audio::Mix, &'static str> {
        check()?;
        if self.variants_left == 0 { return Err("session variant limit exceeded"); }
        if script.frames > self.frames_left { return Err("session mix frame limit exceeded"); }
        self.variants_left -= 1;
        self.frames_left -= script.frames;

        if let Some(root)=&self.wave_scope {
            if root.as_path()!=assets {return Err("wavetable session changed source scope");}
            self.wavetables.check_sources()?;
        }
        let retained=self.wavetables.retained_bytes();
        let bank=crate::wavetable_source::Bank::collect(script,assets,crate::mcp::MAX_INPUT,
           input.get(),MAX_DECODED_BYTES-self.decoded_bytes-retained,
           self.synth_work_left,Some(&self.wavetables),&check).map_err(|e|e.reason)?;
        if self.wave_scope.is_none() && bank.cost.files>0 { self.wave_scope=Some(assets.to_path_buf()); }
        let table_reserve=retained+bank.cost.resident;
        input.set(input.get()-bank.cost.input);
        self.synth_work_left-=bank.cost.work;

        let mut graph_plan = graph::plan(script)?;
        if graph_plan.frame_work > self.bus_work_left { return Err("session bus work limit exceeded"); }
        self.bus_work_left -= graph_plan.frame_work;
        let room_work = graph_plan.prepare_rooms(self.room_work_left, |path, out, remaining| {
            check()?;
            let index = self.resolve(path,table_reserve)?;
            let source = &self.sources.get(index).ok_or("missing decoded impulse")?.1;
            crate::room::Impulse::from_source(source, script.rate, out, remaining)
        })?;
        self.room_work_left -= room_work;

        // Preflight before allocating the accumulator or running any convolution.
        let mut prepared = Vec::with_capacity(script.layers.len());
        for layer in &script.layers {
            check()?;
            if let Some(voice) = layer.note.as_ref().and_then(|note| note.synth.as_ref()) {
                let plan = crate::timeline::voice_shape(script,layer,voice,&bank,Some(&self.wavetables))?;
                let frames = plan.play_frames;
                if frames > self.frames_left { return Err("session mix frame limit exceeded"); }
                let work = crate::timeline::voice_work(voice,script.rate,&plan)?;
                if work > self.synth_work_left { return Err("session voice work limit exceeded"); }
                let fir=crate::timeline::voice_filter_work(&plan);
                if fir > self.filter_work_left { return Err("session resampling work limit exceeded"); }
                self.frames_left -= frames;
                self.synth_work_left -= work;
                self.filter_work_left -= fir;
                prepared.push((None, plan));
                continue;
            }
            let index = self.resolve(&layer.path,table_reserve)?;
            let source = &self.sources.get(index).ok_or("missing decoded source")?.1;
            let plan = crate::timeline::plan(script, source, layer)?;
            let frames = plan.play_frames * layer.plays;
            if frames > self.frames_left { return Err("session mix frame limit exceeded"); }
            let mut work = if let Some(clock) = &plan.bend {
                crate::pitch::work(clock, frames, source.channels(), script.rate, layer.plays)
            } else { filter_work(plan.input_rate, source.channels(), script.rate, frames, layer.plays) };
            if plan.sustain.is_some() {
                let windows = (frames + crate::timeline::SUSTAIN_CHUNK - 1) / crate::timeline::SUSTAIN_CHUNK;
                let reads = frames * plan.processing_rate() as usize / script.rate as usize + windows * 412;
                work += reads * source.channels() as usize * 16;
            }
            if work > self.filter_work_left { return Err("session resampling work limit exceeded"); }
            self.frames_left -= frames;
            self.filter_work_left -= work;
            prepared.push((Some(index), plan));
        }

        self.wavetables.extend(bank.prepare(&check)?)?;
        let tables=&self.wavetables;
        let graph = graph::Render::new(graph_plan)?;
        let sources = &self.sources;
        let conversions = &mut self.conversions;
        let mut voice_rates=crate::stream::RateCache::empty();
        let more_takes = self.variants_left > 0;
        let mixed=graph.master_with(&check, |bus, mix| {
            for (layer, (index, plan)) in script.layers.iter().zip(prepared.iter()) {
                if layer.bus != bus { continue; }
                if let Some(index) = index {
                    let source = &sources.get(*index).ok_or("missing decoded source")?.1;
                    let reusable = more_takes || script.layers.len() > 1 || layer.plays > 1;
                    conversions.render_layer(mix, *index, source, layer, plan, reusable, &check)?;
                } else {
                    let note=layer.note.as_ref().ok_or("missing prepared note")?;
                    let voice=note.synth.as_ref().ok_or("missing prepared voice")?;
                    let source=crate::timeline::voice_window(note,voice,plan,tables,&mut voice_rates,
                        script.rate,0,plan.play_frames,&check)?;
                    crate::timeline::render_layer_checked(mix, &source, layer, plan, &check)?;
                }
            }
            Ok(())
        })?;
        tables.check_sources()?;
        Ok(mixed)
    }
}


pub(crate) fn render_recipe(
    script: &recipe::Recipe, loader: impl FnMut(&str, usize) -> Result<master::SourceAudio, &'static str>,
    check: impl Fn() -> Result<(), &'static str>,
) -> Result<audio::Mix, &'static str> {
    let mut session = RenderSession::new(loader);
    session.variants_left = 1;
    session.render(script,std::path::PathBuf::from(".").as_path(),&std::cell::Cell::new(crate::mcp::MAX_JOB_INPUT),check)
}

pub(crate) fn master_stats_json(rate: u32, channels: u16, frames: usize, format: &str, meter: &master::Meter) -> String {
    format!("{{\"ok\":true,\"rate\":{},\"channels\":{},\"frames\":{},\"sample_format\":\"{}\",\"peak_q20_pcm\":{},\"over_full_scale_samples\":{},\"clipped_samples\":{}}}\n",
        rate, channels, frames, format, meter.peak_q20_pcm, meter.over_full_scale, meter.clipped_samples)
}

pub(crate) struct ExportOptions {
    pub(crate) format: wave::Format,
    pub(crate) channels: OutputChannels,
}

pub(crate) fn encode_result(
    mix: &audio::Mix, options: &ExportOptions,
) -> Result<(Vec<u8>, String, u64, usize), &'static str> {
    let format = &options.format;
    if matches!(format, wave::Format::Pcm16) {
        let (result, stats) = audio::finish_channels(mix, options.channels)?;
        Ok((wave::encode(&result), stats_json(&result, &stats, true), stats.peak, stats.clipped_samples))
    } else {
        let (bytes, meter) = master::encode_master(mix, format, options.channels)?;
        let report = master_stats_json(mix.sample_rate, options.channels.count(),
            audio::mix_frames(mix).len(), master::format_name(format), &meter);
        Ok((bytes, report, meter.peak_q20_pcm, meter.clipped_samples))
    }
}

// The explicit local CLI supports larger author-owned scores than MCP
// requests, but they still share the planner's bounded metadata envelope.

fn read_local_recipe(path: &str) -> Result<String, &'static str> {
    use std::io::Read;
    use std::os::unix::fs::OpenOptionsExt;
    let limit = crate::stream::PLAN_METADATA_BYTES as u64;
    let file = std::fs::OpenOptions::new().read(true)
        .custom_flags(crate::file_open::read_flags(true)?)
        .open(path).map_err(|_| "cannot read recipe")?;
    let meta = file.metadata().map_err(|_| "cannot inspect opened recipe")?;
    if !meta.file_type().is_file() { return Err("recipe must be a regular file"); }
    if meta.len() > limit { return Err("local recipe exceeds planning metadata byte limit"); }
    let mut bytes = Vec::new();
    // The descriptor can grow after metadata admission. Never read past
    // one lookahead byte, regardless of the current pathname or file size.
    file.take(limit + 1).read_to_end(&mut bytes).map_err(|_| "cannot read recipe")?;
    if bytes.len() as u64 > limit { return Err("local recipe exceeds planning metadata byte limit"); }
    String::from_utf8(bytes).map_err(|_| "cannot read recipe")
}


fn evaluate(path: &str, output: &str, options: &ExportOptions) -> Result<(), &'static str> {
    use std::os::unix::fs::OpenOptionsExt;

    let deadline=crate::render_budget::Deadline::start()?;
    let check=||deadline.check();
    check()?;
    let source = read_local_recipe(path)?;
    let root = std::path::PathBuf::from(".");
    let script = recipe::parse_stream(&source,root.as_path()).map_err(|e|e.reason)?;
    let limits = crate::preflight::Limits { asset_bytes: CLI_WAV_CONTAINER_BYTES,
        job_bytes: crate::stream::READ_BYTES, decoded_bytes: MAX_DECODED_BYTES };
    // The exact same scoped instrument name wins before any descriptor is
    // opened, including when a direct layer appeared earlier in the recipe.
    let mut scoped = std::collections::BTreeSet::new();
    for layer in &script.layers {
        if layer.note.is_some() && !layer.path.is_empty() { scoped.insert(layer.path.as_str()); }
    }
    let (plan,sources) = crate::stream_io::plan(&script,root.as_path(),&limits,true,
        |name| open_local(name, !scoped.contains(name)), &check).map_err(|e|e.reason)?;

    let _lease=crate::render_budget::reserve(plan.work.weighted_units)?;
    check()?;

    // Stage alongside the explicitly named destination. A finished WAV is
    // linked in exactly once, without ever opening an existing target to write.
    let destination = std::path::PathBuf::from(output);
    let parent = destination.parent().ok_or("cannot identify output folder")?;
    let name = destination.file_name().and_then(|part| part.to_str()).ok_or("output needs a file name")?;
    crate::file_open::check_non_mint_output(name)?;
    let stage = parent.join(format!(".nora-cli-{}.tmp",crate::mcp::job_id()?));
    let mut file = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600)
        .open(stage.as_path()).map_err(|_| "cannot stage output beside destination")?;
    let report = crate::stream_io::write(&mut file,&script,plan,sources,options,&check);
    drop(file);
    let result = report.and_then(|report|{
        check()?;
        std::fs::hard_link(stage.as_path(),destination.as_path())
            .map_err(|_| "cannot publish fresh output (target must not exist and folder must support hard links)")?;
        Ok(report)
    });
    // No filename or partial bytes were published if stream validation,
    // rendering, flush, or the final no-replace publication failed.
    let _ = std::fs::remove_file(stage.as_path());
    say(&result?);
    Ok(())
}


fn eval_args(recipe: &str, args: &[String]) -> Result<(), &'static str> {
    if args.len() % 2 != 0 { return Err("eval options must have a value"); }
    let mut out = None;
    let mut format = None;
    let mut channels = None;
    let mut pair = 0;
    while pair < args.len() {
        let value = args[pair + 1].as_str();
        match args[pair].as_str() {
            "--out" if out.is_none() => out = Some(value),
            "--format" if format.is_none() => format = Some(master::select_format(value)?),
            "--channels" if channels.is_none() => {
                let count = value.parse::<usize>().map_err(|_| "channels must be 1 (mono) or 2 (stereo)")?;
                channels = Some(OutputChannels::from_count(count)?);
            }
            _ => return Err("unknown or duplicate eval option"),
        }
        pair += 2;
    }
    let output = out.ok_or("eval requires --out FILE.wav")?;
    let options = ExportOptions {
        format: format.unwrap_or(wave::Format::Pcm16),
        channels: channels.unwrap_or(OutputChannels::Stereo),
    };
    evaluate(recipe, output, &options)
}


fn selftest() -> Result<(), &'static str> {
    crate::mcp::selftest_output_namespace()?;
    crate::render_budget::selftest()?;
    crate::mcp::selftest_stream_publication()?;
    wave::selftest_output_geometry()?;
    resample::selftest()?;
    crate::analysis::selftest()?;
    crate::sample_root::selftest()?;
    crate::sample_root_view::selftest()?;
    crate::effects::selftest()?;
    crate::acoustics::selftest()?;
    crate::moddelay::selftest()?;
    crate::phaser::selftest()?;
    crate::send::selftest()?;
    crate::pattern_transform::selftest()?;
    crate::mcp::selftest_archive_queue_classes()?;
    crate::stream::selftest()?;
    let mut clip = audio::Audio { sample_rate: 48000, channels: 1, samples: Vec::new() };
    clip.samples.push(20000);
    clip.samples.push(-20000);
    let restored = wave::decode(&wave::encode(&clip))?;
    assert!(restored.samples.len() == 2 && restored.samples[1] == -20000);
    let mut mix = audio::mixer(48000, 4)?;
    audio::layer(&mut mix, &restored, 1, 1000, -1000, 0)?;
    audio::layer(&mut mix, &restored, 1, 1000, 0, 0)?;
    let (output, stats) = audio::finish(&mix)?;
    assert!(output.samples[0] == 0 && output.samples[2] == 32767 && output.samples[3] == 20000);
    assert!(output.samples[4] == -32768 && output.samples[5] == -20000);
    assert!(stats.peak == 40000 && stats.clipped_samples == 2);
    assert!(wave::decode(b"RIFF").is_err());
    assert!(recipe::parse("layer a.wav 0 1000 0 0", std::path::PathBuf::from(".").as_path()).is_err());
    Ok(())
}


fn inspect_instrument(name:&str, args:&[String]) -> Result<(),&'static str> {
    let usage="expected inspect FILE.nori [--offset N] [--limit N] [--revision ID]";
    if args.len()%2!=0 { return Err(usage); }
    let mut offset=None;
    let mut limit=None;
    let mut revision=None;
    for pair in args.chunks_exact(2) {
        let value=pair[1].as_str();
        match pair[0].as_str() {
            "--offset" if offset.is_none() => offset=Some(value.parse::<usize>().map_err(|_|"expected instrument page offset")?),
            "--limit" if limit.is_none() => limit=Some(value.parse::<usize>().map_err(|_|"expected instrument page limit")?),
            "--revision" if revision.is_none() => revision=Some(value),
            _=>return Err(usage),
        }
    }
    let root=std::path::PathBuf::from(".");
    let page=crate::instrument::inspect_page(root.as_path(),name,offset.unwrap_or(0),
        limit.unwrap_or(crate::instrument::INSPECT_ZONES),revision)?;
    say(&format!("{}\n",page));
    Ok(())
}


fn dispatch() -> Result<(), &'static str> {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 2 { say(SPEC); return Ok(()); }
    match args[1].as_str() {
        "spec" | "version" | "--version" | "--help" => { say(SPEC); Ok(()) }
        "inspect" if args.len() >= 3 && crate::file_open::instrument_name(&args[2]) => {
            inspect_instrument(&args[2],&args[3..])
        }
        "inspect" if args.len() == 3 && crate::preset::name(&args[2]) => {
            let rack = crate::preset::read(std::path::PathBuf::from(".").as_path(), &args[2])?;
            say(&format!("{}\n", rack.summary()));
            Ok(())
        }
        "inspect" if args.len() == 3 => {
            let clip = load(&args[2], true)?;
            if let master::SourceAudio::Pcm16(pcm) = &clip {
                say(&stats_json(pcm, &audio::inspect(pcm), false));
            } else {
                let frames = audio::pcm_frames(&clip)?;
                say(&master_stats_json(clip.rate(), clip.channels(), frames, clip.format_name(), &master::inspect(&clip)));
            }
            Ok(())
        }
        "eval" if args.len() >= 3 => eval_args(&args[2], &args[3..]),
        "mcp" | "library" if args.len() >= 6 && args[2] == "--assets" && args[4] == "--outputs" => {
            let writable = args.get(6).map(|s| s.as_str()) == Some("--writable-assets");
            let next = if writable { 7 } else { 6 };
            if args[1] == "mcp" && args.len() == next {
                crate::mcp::run(&args[3], &args[5], writable, None)
            } else if args[1] == "library" && args.len() == next + 1 {
                crate::mcp::run(&args[3], &args[5], writable,
                    Some((crate::mcp::LocalOperation::Library, &args[next])))
            } else { Err("invalid library or MCP arguments") }
        }
        "stems" | "meters" | "preview" if args.len() == 7 &&
            args[2] == "--assets" && args[4] == "--outputs" => {
            let operation = match args[1].as_str() {
                "stems" => crate::mcp::LocalOperation::Stems,
                "meters" => crate::mcp::LocalOperation::Meters,
                _ => crate::mcp::LocalOperation::Preview,
            };
            crate::mcp::run(&args[3], &args[5], false, Some((operation, &args[6])))
        }
        "selftest" if args.len() == 2 => { selftest()?; say("{\"ok\":true}\n"); Ok(()) }
        _ => Err("invalid invocation; run nora spec"),
    }
}


pub fn run() {
    if let Err(error) = dispatch() {
        let _ = std::io::Write::write_all(&mut std::io::stderr(), error.as_bytes());
        let _ = std::io::Write::write_all(&mut std::io::stderr(), b"\n");
        std::process::exit(1);
    }
}
