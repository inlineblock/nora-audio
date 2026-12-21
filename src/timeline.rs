// Plan each layer before touching the mix. No cropped or repeated PCM copies.
use crate::{audio, effects, granular_carrier, granular_source, held_profile, master, note_amp, pitch, recipe, resample, sustain, wavetable_source};

pub(crate) struct Plan {
    pub source_count: usize,
    pub input_rate: u32,
    fade_out: usize,
    pub play_frames: usize,
    pub stride: usize,
    pub render_start:usize,
    pub end: usize,
    pub sustain: Option<sustain::Loop>,
    pub bend: Option<pitch::Clock>,
    pub synth_bend: Option<pitch::Clock>,
    pub synth_envelope: Option<held_profile::Envelope>,
    pub(crate) granular:Option<granular_carrier::Admitted>,
    pub amp: Option<note_amp::Prepared<effects::Automation>>,
}

impl Plan {
    pub(crate) fn processing_rate(&self) -> u32 { self.bend.as_ref().map_or(self.input_rate, |clock| clock.max_rate) }
}

fn exceeds_span(left: usize, right: usize, span: usize) -> bool {
    left > span || right > span - left
}

pub(crate) fn plan(
    script: &recipe::Recipe, source: &impl audio::SampleSource, layer: &recipe::Layer,
) -> Result<Plan, &'static str> {
    plan_shape(script, audio::pcm_frames(source)?, source.rate(), layer)
}

pub(crate) fn plan_shape(
    script: &recipe::Recipe, frames: usize, input_rate: u32, layer: &recipe::Layer,
) -> Result<Plan, &'static str> {
    plan_shape_lifted(script,frames,input_rate,layer,None)
}

fn plan_shape_lifted(
    script:&recipe::Recipe,frames:usize,input_rate:u32,layer:&recipe::Layer,
    grain_shape:Option<granular_source::Shape>,
)->Result<Plan,&'static str>{
    if layer.transition_source_rate.map_or(false, |declared| declared!=input_rate) {
        return Err("recorded transition rate does not match the opened source");
    }
    if layer.anchor.as_ref().map_or(false,|anchor|anchor.rate!=input_rate) {
        return Err("anchor source rate does not match the opened source");
    }
    let available = script.frames-layer.start;
    let synth_envelope = if let Some(note) = layer.note.as_ref() {
        if let Some(voice) = note.synth.as_ref() {
            let (span,after_gate)=note.held_gate(available,script.rate);
            voice.held(script.rate,span-after_gate,available)?
        } else { None }
    } else { None };
    let frames=synth_envelope.as_ref().map_or(frames,|envelope|envelope.frames());
    let end = layer.source_out.unwrap_or(frames);
    if layer.source_in >= end || end > frames { return Err("source range outside recording or empty"); }
    if !layer.resample && input_rate != script.rate {
        return Err("sample-rate mismatch; add resample to the layer");
    }
    let count = end - layer.source_in;
    let input_rate = match &layer.note {
        Some(note) => note.source_clock(input_rate)?,
        None => input_rate,
    };
    let sustain = layer.note.as_ref().and_then(|note| note.sustain);
    let (mut bend,synth_bend,granular)=if let Some(note)=&layer.note {
        if let Some(voice)=note.synth.as_ref() {
            if let Some(wavetable_source::Request::Granular(spec))=voice.prepared_source(){
                let source=grain_shape.ok_or("missing admitted granular recording")?;
                let gate=synth_envelope.as_ref().ok_or("missing held granular note gate")?;
                let shifted=pitch::rate_shift(source.rate,i16::from(voice.key())-i16::from(spec.root))?;
                let contour=note.bend_clock(shifted)?;
                let planned=granular_carrier::Admitted::plan(source,spec,shifted,script.rate,contour.as_ref(),gate)?;
                (None,contour,Some(planned))
            }else{
                let contour=note.bend_clock(crate::voice::PHASE_RATE)?;
                let _=voice.peak_step(script.rate,contour.as_ref())?;
                (None,contour,None)
            }
        } else { (note.bend_clock(input_rate)?,None,None) }
    } else { (None,None,None) };
    let mut preroll=0;
    let mut render_start=layer.start;
    if let Some((anchor,floor))=layer.note.as_ref().and_then(|note|note.acoustic_anchor()){
        if layer.source_in!=0 || layer.source_out.is_some() {
            return Err("anchored sampled notes keep their authored source window");
        }
        if anchor>=end {return Err("acoustic anchor lies outside the sampled take");}
        preroll=if let Some(clock)=&mut bend {clock.anchor_start(anchor,script.rate)?}
            else {resample::convert_count(anchor,input_rate,script.rate)?};
        let at_anchor=bend.as_ref().map_or_else(
            ||(preroll as u64*input_rate as u64/script.rate as u64) as usize,
            |clock|clock.sample(preroll,script.rate));
        if at_anchor>=end {return Err("acoustic anchor has no playable frame at note arrival");}
        if sustain.map_or(false,|looped|at_anchor>=looped.end-looped.blend) {
            return Err("acoustic anchor must precede the first sustain loop seam");
        }
        render_start=layer.start.checked_sub(preroll)
            .ok_or("acoustic anchor needs more mix pre-roll before the note")?;
        if render_start<floor {return Err("acoustic anchor needs more pre-roll inside the selected section");}
    }
    let (length, fade_out, source_count) = if let Some(envelope) = &synth_envelope {
        // The oscillator releases from the authored gate; don't double-fade.
        (envelope.frames(),0,envelope.frames())
    } else if let Some(looped) = sustain {
        if looped.end > end { return Err("sustain loop outside recording"); }
        let note = layer.note.as_ref().ok_or("missing sustained note")?;
        let (held, fade) = note.held_gate(available, script.rate);
        if held == 0 { return Err("empty sustained note"); }
        let length=preroll+held;
        // The virtual timeline extends through the last FIR tap. No
        // truncated gate or note boundary clamps the meaning of a tap.
        let virtual_count = if let Some(clock) = &bend { clock.sample(length - 1, script.rate) + 206 }
            else if input_rate == script.rate { length }
            else { (length - 1) * input_rate as usize / script.rate as usize + 206 };
        (length, fade, virtual_count)
    } else {
        let natural = if let Some(clock) = &bend {
            clock.one_shot_frames(count, script.rate, script.frames - render_start + 1)
        } else { resample::convert_count(count, input_rate, script.rate)? };
        let (length, fade) = match &layer.note {
            Some(note) => {
                if preroll!=0 && natural<=preroll {return Err("acoustic anchor has no playable frame at note arrival");}
                let (held,fade)=note.gate(natural-preroll,script.rate);
                (preroll+held,fade)
            },
            None => (natural, layer.fade_out),
        };
        (length, fade, count)
    };
    if layer.plays == 0 || layer.plays > crate::stream::SCHEDULE_CAPACITY {
        return Err("layer plays exceed mixer budget");
    }
    if layer.seam == 1 || (layer.seam != 0 && layer.plays == 1) || layer.seam >= length {
        return Err("seam requires repeated plays and must be shorter than one play");
    }
    // Count both endpoints for each complementary crossfade, not for a plain fade.
    let incoming = layer.fade_in.checked_add(if layer.from_previous { 1 } else { 0 }).ok_or("invalid fade-in")?;
    let outgoing = fade_out.checked_add(if layer.required_end.is_some() { 1 } else { 0 }).ok_or("invalid fade-out")?;
    if layer.plays == 1 {
        if exceeds_span(incoming, outgoing, length) { return Err("fades overlap or exceed clip length"); }
    } else if exceeds_span(incoming, layer.seam, length) || exceeds_span(layer.seam, outgoing, length)
        || (layer.plays > 2 && layer.seam > length / 2) {
        return Err("loop seams and fades cannot overlap within a play");
    }
    if let Some(anchor)=layer.anchor.as_ref() {
        if anchor.frame as usize>=end { return Err("anchor must lie inside the source range"); }
        let lead=anchor.lead(layer.source_in,script.rate)?;
        if lead>=length { return Err("anchor has no rendered sample inside the layer"); }
        if layer.start.checked_add(lead)!=Some(anchor.target as usize) {
            return Err("layer start and crop no longer align to anchor");
        }
        let first=lead.checked_sub(anchor.before as usize)
            .ok_or("protected anchor span crosses a crop, fade or crossfade")?;
        let stop=lead+anchor.after as usize;
        // Existing join endpoints are still part of the defined crossfade.
        if first<incoming || stop>length-outgoing {
            return Err("protected anchor span crosses a crop, fade or crossfade");
        }
    }
    let stride = length - layer.seam;
    // A play has at least one frame and every additional play advances by stride.
    if exceeds_span(render_start, length, script.frames)
        || layer.plays - 1 > (script.frames - render_start - length) / stride {
        return Err("layer plays do not fit mix duration");
    }
    let end = render_start + length + (layer.plays - 1) * stride;
    if layer.required_end.map_or(false, |required| required != end) {
        return Err("xfade must equal the exact overlap with preceding layer");
    }
    let amp = if let Some(note) = &layer.note {
        let hold=if let Some(envelope)=&synth_envelope {envelope.note_off()}
            else if sustain.is_some() {length-preroll-fade_out} else {length-preroll};
        let mut amp=note.amp_clock(hold)?;
        if let Some(curve)=&mut amp {curve.set_preroll(preroll);}
        amp
    } else { None };
    Ok(Plan { source_count, input_rate, fade_out, play_frames: length, stride, render_start, end, sustain, bend, synth_bend, synth_envelope, granular, amp })
}

pub(crate) fn voice_shape(script:&recipe::Recipe,layer:&recipe::Layer,voice:&crate::voice::Strike,
   sources:&wavetable_source::Bank,prior:Option<&wavetable_source::Prepared>)->Result<Plan,&'static str>{
    let shape=match voice.prepared_source(){
        Some(wavetable_source::Request::Granular(spec))=>Some(sources.grain_shape(spec,prior)?),
        _=>None
    };
    plan_shape_lifted(script,voice.frames(script.rate),script.rate,layer,shape)
}

pub(crate) fn voice_work(voice:&crate::voice::Strike,rate:u32,plan:&Plan)->Result<usize,&'static str>{
    if let Some(grain)=&plan.granular {Ok(grain.edit.bound.weighted_work)}
    else{voice.work(rate,plan.play_frames,plan.synth_bend.as_ref())}
}

pub(crate) fn voice_filter_work(plan:&Plan)->usize {
    plan.granular.as_ref().map_or(0,|g|g.edit.bound.resample_work+g.filter_setup)
}

pub(crate) fn voice_window(
    note:&crate::instrument::Note,voice:&crate::voice::Strike,plan:&Plan,
    sources:&wavetable_source::Prepared,rates:&mut crate::stream::RateCache,
    rate:u32,first:usize,length:usize,check:&impl Fn()->Result<(),&'static str>,
)->Result<master::SourceAudio,&'static str>{
    if let Some(grain)=&plan.granular{
        let Some(wavetable_source::Request::Granular(spec))=voice.prepared_source()
            else{return Err("prepared granular note has no typed source");};
        let prepared=sources.granular(spec)?;
        let envelope=plan.synth_envelope.as_ref().ok_or("missing held granular envelope")?;
        let dynamic=plan.synth_bend.is_some();
        let filter=if grain.input!=rate || dynamic {Some(rates.get(grain.peak,rate,dynamic)?)}else{None};
        let mut audio=vec![0i64;length];
        let mut step=0;
        while step<length{
            check()?;
            let n=(length-step).min(crate::effects::MAX_BLOCK_FRAMES);
            let c=granular_carrier::Clock{input:grain.input,output:rate,bend:plan.synth_bend.as_ref()};
            granular_carrier::render_into(&grain.edit,&prepared.phases,&prepared.audio,c,filter,envelope,
                first+step,&mut audio[step..step+n],&crate::voice::sine,check)?;
            step+=n;
        }
        Ok(master::pcm24_source_q20(rate,1,audio))
    }else{
        let table=sources.get(voice.table())?;
        voice.window(rate,first,length,plan.synth_bend.as_ref(),plan.synth_envelope.as_ref(),(table,note.authored_span()),check)
    }
}

pub(crate) fn placement<'a>(layer: &recipe::Layer, plan: &'a Plan, index: usize) -> audio::Placement<'a> {
    let crossfade = if layer.seam == 0 { 0 } else { layer.seam - 1 };
    audio::Placement {
        start: plan.render_start + index * plan.stride,
        gain: layer.gain,
        pan: layer.pan,
        fade_in: if index == 0 { layer.fade_in } else { crossfade },
        fade_out: if index + 1 == layer.plays { plan.fade_out } else { crossfade },
        amp: plan.amp.as_ref(),
    }
}

pub(crate) const SUSTAIN_CHUNK: usize = 4096;

pub(crate) fn render_sustain(
    mix: &mut audio::Mix, plan: &Plan, placement: &audio::Placement, channels: u16,
    filter: Option<&resample::Filter>, cursor: usize, count: usize,
    check: &impl Fn() -> Result<(), &'static str>,
    mut load: impl FnMut(usize, usize, &mut sustain::Window) -> Result<(), &'static str>,
) -> Result<(), &'static str> {
    let looped = plan.sustain.ok_or("missing prepared sustain loop")?;
    let mut step = 0;
    while step < count {
        check()?;
        let play_at = cursor + step;
        let n = SUSTAIN_CHUNK.min(count - step);
        let (first, span) = if let Some(filter) = filter {
            if let Some(clock) = &plan.bend { filter.footprint_bend(clock, play_at, n, plan.source_count) }
            else { filter.footprint(play_at, n, plan.source_count) }
        } else {
            (play_at, n)
        };
        let pcm = sustain::Window::assemble(looped, plan.input_rate, channels, first, span, check,
            |start, len, window| load(start, len, window))?;
        let placed = audio::Placement { start: placement.start + step, gain: placement.gain,
            pan: placement.pan, fade_in: placement.fade_in, fade_out: placement.fade_out, amp: placement.amp };
        if step != 0 { audio::resume_mix_layer(mix)?; }
        if let Some(filter) = filter {
            if let Some(clock) = &plan.bend {
                resample::segment_bend(mix, &pcm, first, 0, plan.source_count, &placed, filter,
                    clock, plan.play_frames, play_at, n, check)?;
            } else {
                resample::segment(mix, &pcm, first, 0, plan.source_count, &placed, filter,
                    plan.play_frames, play_at, n, check, |_| {})?;
            }
        } else {
            let width = channels as usize;
            audio::layer_window_from(mix, plan.play_frames, play_at, n, &placed, check, |offset| {
                let index = (offset - first) * width;
                let left = audio::SampleSource::sample_q20(&pcm, index);
                (left, if width == 1 { left } else { audio::SampleSource::sample_q20(&pcm, index + 1) })
            })?;
        }
        step += n;
    }
    Ok(())
}

// A pitched recording has the same PCM, but a different playback clock.
// Keep the original sample representation and all existing range checks.
pub(crate) struct Playback<'a, S> {
    pub source: &'a S,
    pub rate: u32,
}

impl<S: audio::SampleSource> audio::SampleSource for Playback<'_, S> {
    fn rate(&self) -> u32 { self.rate }
    fn channels(&self) -> u16 { self.source.channels() }
    fn sample_count(&self) -> usize { self.source.sample_count() }
    fn sample_q20(&self, index: usize) -> i64 { self.source.sample_q20(index) }
    fn pcm16(&self) -> Option<&[i16]> { self.source.pcm16() }
}

pub(crate) fn render_layer(
    mix: &mut audio::Mix, source: &impl audio::SampleSource, layer: &recipe::Layer, plan: &Plan,
) -> Result<(), &'static str> {
    render_layer_checked(mix, source, layer, plan, &|| Ok(()))
}

pub(crate) fn render_layer_checked(
    mix: &mut audio::Mix, source: &impl audio::SampleSource, layer: &recipe::Layer, plan: &Plan,
    check: &impl Fn() -> Result<(), &'static str>,
) -> Result<(), &'static str> {
    let playing = Playback { source, rate: plan.input_rate };
    for index in 0..layer.plays {
        check()?;
        let placement = placement(layer, plan, index);
        if plan.sustain.is_some() {
            let filter = if plan.input_rate != mix.sample_rate || plan.bend.is_some() {
                Some(resample::prepare_mode(plan.processing_rate(), mix.sample_rate, plan.bend.is_some())?)
            } else { None };
            render_sustain(mix, plan, &placement, source.channels(), filter.as_ref(), 0, plan.play_frames,
                check, |first, count, window| window.add(source, 0, first, count, check))?;
        } else if let Some(clock) = &plan.bend {
            let filter = resample::prepare_mode(clock.max_rate, mix.sample_rate, true)?;
            resample::segment_bend(mix, &playing, 0, layer.source_in, plan.source_count, &placement,
                &filter, clock, plan.play_frames, 0, plan.play_frames, check)?;
        } else if plan.input_rate == mix.sample_rate {
            audio::layer_range_checked(mix, &playing, layer.source_in, plan.play_frames, &placement, check)?;
        } else {
            let filter = resample::prepare(plan.input_rate, mix.sample_rate)?;
            resample::layer_prepared_checked(mix, &playing, layer.source_in, plan.source_count,
                &placement, &filter, plan.play_frames, check, |_| {})?;
        }
    }
    Ok(())
}
