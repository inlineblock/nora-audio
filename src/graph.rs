// Resolve bus names and dependencies once, outside the DSP loop.
use crate::{audio, effects, recipe, room, routing, send};

pub(crate) const MAX_BUS_WORK: usize = 64_000_000;
pub(crate) const MAX_STREAM_EFFECT_STATE: usize = 64 * 1024 * 1024;
const MAX_GRAPH_STORAGE_FRAMES: usize = 8_388_608; // 128 MiB of stereo Q20 pairs


enum Stage {
    Ready(effects::Effect),
    Room(room::Spec),
}


struct CompiledBus {
    stages: Vec<Stage>,
    output: Option<usize>,
    sends: Vec<send::Send>,
    key: Option<usize>,
    process: bool,
}


pub(crate) struct Plan {
    rate: u32,
    frames: usize,
    order: Vec<usize>,
    buses: Vec<CompiledBus>,
    key_readers: [usize; routing::MAX_BUSES],
    pub(crate) frame_work: usize,
    send_state_bytes: usize,
    rooms: room::Assets,
}

pub(crate) fn plan(script: &recipe::Recipe) -> Result<Plan, &'static str> {
    plan_with_limits(script,false,MAX_BUS_WORK,&||Ok(()))
}

pub(crate) fn stream_plan(script:&recipe::Recipe,job_limit:usize,check:&impl Fn()->Result<(),&'static str>) -> Result<Plan, &'static str> {
    plan_with_limits(script,true,job_limit,check)
}

fn plan_with_limits(script:&recipe::Recipe,streaming:bool,work_limit:usize,check:&impl Fn()->Result<(),&'static str>) -> Result<Plan,&'static str> {
    let count = script.buses.len();
    if count == 0 || count > routing::MAX_BUSES { return Err("invalid number of buses"); }
    if !streaming && count > 1 && script.frames > MAX_GRAPH_STORAGE_FRAMES / count {
        return Err("bus graph exceeds memory budget; shorten the mix or use fewer buses");
    }
    let mut compiled = Vec::with_capacity(count);
    let mut edges = [[false; routing::MAX_BUSES]; routing::MAX_BUSES];
    let mut per_frame_cost = 0;
    let mut send_state_bytes = 0;
    let mut key_readers = [0; routing::MAX_BUSES];
    for (index, bus) in script.buses.iter().enumerate() {
        check()?;
        let output = match &bus.output_name {
            Some(name) => Some(routing::find(&script.buses, name.as_str()).ok_or("bus routes to an unknown output bus")?),
            None => None,
        };
        if index == 0 && output.is_some() { return Err("master bus cannot route elsewhere"); }
        if index != 0 && output.is_none() { return Err("bus must route toward master"); }
        if let Some(output) = output {
            edges[index][output] = true;
            per_frame_cost += 1;
        }
        let mut sends = Vec::new();
        for edge in &bus.sends {
            let points = edge.points.as_deref();
            send_state_bytes += send::Authored::storage(points);
            if send_state_bytes > MAX_STREAM_EFFECT_STATE { return Err("send controls exceed the shared graph state budget"); }
            if !send::Authored::active(edge.milli, points) { continue; }
            per_frame_cost += if points.is_some() { 6 } else { 3 };
            edges[index][edge.target] = true;
            sends.push(edge.compile()?);
        }
        let mut key = None;
        let mut stages = Vec::with_capacity(bus.effects.len());
        for spec in &bus.effects {
            if let Some(name) = spec.key_bus() {
                let source = routing::find(&script.buses, name).ok_or("effect references an unknown key bus")?;
                if key.is_some() && key != Some(source) {
                    return Err("a bus can use only one sidechain key bus");
                }
                key = Some(source);
                edges[source][index] = true;
                per_frame_cost += 1;
            }
            if let routing::EffectSpec::Room(spec) = spec {
                spec.validate(script.rate)?;
                stages.push(Stage::Room(spec.clone()));
            } else {
                stages.push(Stage::Ready(spec.bind(script.rate)?));
            }
            per_frame_cost += 1;
        }
        if let Some(source) = key { key_readers[source] += 1; }
        compiled.push(CompiledBus { stages, output, sends, key, process: !bus.effects.is_empty() });
    }
    let frame_work = script.frames.checked_mul(per_frame_cost).ok_or("bus graph effect work exceeds budget")?;
    if frame_work > work_limit { return Err("bus graph effect work exceeds budget"); }

    // Stable Kahn traversal: among currently ready buses, prefer declaration
    // order. A source precedes every destination it is routed or keyed into.
    let mut order = Vec::with_capacity(count);
    let mut ready = [false; routing::MAX_BUSES];
    while order.len() < count {
        check()?;
        let mut next = None;
        for candidate in 0..count {
            if ready[candidate] { continue; }
            let mut waiting = false;
            for source in 0..count {
                if edges[source][candidate] && !ready[source] { waiting = true; break; }
            }
            if !waiting { next = Some(candidate); break; }
        }
        let chosen = next.ok_or("bus graph contains a routing or sidechain cycle")?;
        ready[chosen] = true;
        order.push(chosen);
    }
    Ok(Plan { rate: script.rate, frames: script.frames, order, buses: compiled, key_readers, frame_work, send_state_bytes, rooms: room::Assets::new() })
}

impl Plan {
    // Only follow compiled audio edges: an unrelated key still runs unchanged.
    // The current check deliberately refuses a mute that would alter a declared
    // key even if the signal would be masked or the edge gain later becomes zero.
    pub(crate) fn diagnosis_reaches_key(&self, bus:usize)->bool {
        let mut reached=[false;routing::MAX_BUSES];
        reached[bus]=true; // caller selects an admitted layer's bus
        for &i in &self.order {
            if !reached[i]{continue;}
            if self.key_readers[i]!=0{return true;}
            let bus=&self.buses[i];
            if let Some(parent)=bus.output{reached[parent]=true;}
            for send in &bus.sends{reached[send.target]=true;}
        }
        false
    }

    pub(crate) fn prepare_rooms(
        &mut self, work_left: usize,
        load: impl FnMut(&str, Option<usize>, usize) -> Result<room::Impulse, &'static str>,
    ) -> Result<usize, &'static str> {
        self.prepare_rooms_limited(work_left, None, load)
    }

    pub(crate) fn prepare_stream_rooms(
        &mut self, work_left: usize,
        load: impl FnMut(&str, Option<usize>, usize) -> Result<room::Impulse, &'static str>,
    ) -> Result<usize, &'static str> {
        self.prepare_rooms_limited(work_left, Some(MAX_STREAM_EFFECT_STATE - self.send_state_bytes), load)
    }

    fn prepare_rooms_limited(
        &mut self, work_left: usize, max_resident: Option<usize>,
        mut load: impl FnMut(&str, Option<usize>, usize) -> Result<room::Impulse, &'static str>,
    ) -> Result<usize, &'static str> {
        let mut rooms = room::Assets::new();
        let mut cumulative_state = 0usize;
        for bus in &self.buses {
            let mut memory = 0;
            for stage in &bus.stages {
                if let Stage::Room(spec) = stage {
                    rooms.admit(spec, self.rate, self.frames, &mut memory, work_left, &mut load)?;
                }
            }
            cumulative_state = cumulative_state.checked_add(memory).ok_or("room state exceeds memory budget")?;
            if max_resident.map_or(false, |limit| cumulative_state > limit) {
                return Err("all streaming room processors share one aggregate memory budget");
            }
        }
        let used = rooms.work;
        self.rooms = rooms;
        Ok(used)
    }
}

fn bind_chain(
    bus: &mut CompiledBus, rate: u32, rooms: &room::Assets,
) -> Result<effects::Chain, &'static str> {
    let mut chain = effects::Chain::new(rate)?;
    let stages = std::mem::replace(&mut bus.stages, Vec::new());
    for stage in stages {
        let effect = match stage {
            Stage::Ready(effect) => effect,
            Stage::Room(spec) => effects::room_effect(spec.bind(rate, rooms)?),
        };
        chain.push(effect)?;
    }
    Ok(chain)
}


pub(crate) struct Render {
    plan: Plan,
    mixes: Vec<Option<audio::Mix>>,
}

fn destination_and_source(
    mixes: &mut [Option<audio::Mix>], destination: usize, source: usize,
) -> Result<(&mut audio::Mix, &audio::Mix), &'static str> {
    assert!(source != destination);
    let (destination, source) = if destination < source {
        let (before, after) = mixes.split_at_mut(source);
        (&mut before[destination], &after[0])
    } else {
        let (before, after) = mixes.split_at_mut(destination);
        (&mut after[0], &before[source])
    };
    Ok((
        destination.as_mut().ok_or("missing destination bus buffer")?,
        source.as_ref().ok_or("missing source bus buffer")?,
    ))
}

fn ensure_mix(
    mixes: &mut [Option<audio::Mix>], index: usize, rate: u32, frames: usize,
) -> Result<&mut audio::Mix, &'static str> {
    let slot = mixes.get_mut(index).ok_or("invalid layer bus")?;
    if slot.is_none() { *slot = Some(audio::mixer(rate, frames)?); }
    slot.as_mut().ok_or("missing bus buffer")
}

fn run_effects(
    chain: &mut effects::Chain, frames: &mut [(i64, i64)], key: Option<&[(i64, i64)]>,
    check: &impl Fn() -> Result<(), &'static str>,
) -> Result<(), &'static str> {
    let mut start = 0;
    while start < frames.len() {
        check()?;
        let end = (start + effects::MAX_BLOCK_FRAMES).min(frames.len());
        let key_block = key.map(|source| &source[start..end]);
        chain.process(&mut frames[start..end], key_block)?;
        start = end;
    }
    Ok(())
}

impl Render {
    pub(crate) fn new(plan: Plan) -> Result<Render, &'static str> {
        let mut mixes = Vec::with_capacity(plan.buses.len());
        for _ in &plan.buses { mixes.push(None); }
        Ok(Render { plan, mixes })
    }

    pub(crate) fn bus(&mut self, index: usize) -> Result<&mut audio::Mix, &'static str> {
        ensure_mix(&mut self.mixes, index, self.plan.rate, self.plan.frames)
    }

    pub(crate) fn master(self) -> Result<audio::Mix, &'static str> {
        self.master_with(&|| Ok(()), |_, _| Ok(()))
    }

    // Lazily render authored layers at their bus, then process effects and
    // route them in the original topological order. Integer sums don't round
    // before effects, so contributing layers late is exact, not float reordering.
    pub(crate) fn master_with(
        mut self, check: &impl Fn() -> Result<(), &'static str>,
        mut render_layers: impl FnMut(usize, &mut audio::Mix) -> Result<(), &'static str>,
    ) -> Result<audio::Mix, &'static str> {
        let mut key_readers = self.plan.key_readers;
        for index in &self.plan.order {
            check()?;
            let index = *index;
            let bus = &mut self.plan.buses[index];
            let mix = ensure_mix(&mut self.mixes, index, self.plan.rate, self.plan.frames)?;
            render_layers(index, mix)?;
            if bus.process {
                // The processors are scoped to the live bus. In particular,
                // never retain a measured-room FFT bank for already routed buses.
                let mut chain = bind_chain(bus, self.plan.rate, &self.plan.rooms)?;
                if let Some(key) = bus.key {
                    let (output, key_mix) = destination_and_source(&mut self.mixes, index, key)?;
                    run_effects(&mut chain, audio::mix_frames_mut(output), Some(audio::mix_frames(key_mix)), check)?;
                    key_readers[key] -= 1;
                    if key_readers[key] == 0 { let _ = self.mixes[key].take(); }
                } else {
                    run_effects(&mut chain, audio::mix_frames_mut(mix), None, check)?;
                }
            }
            // Observe the same post-rack buffer before any primary take.
            for edge in &mut bus.sends {
                ensure_mix(&mut self.mixes, edge.target, self.plan.rate, self.plan.frames)?;
                let (dest, signal) = destination_and_source(&mut self.mixes, edge.target, index)?;
                edge.apply(audio::mix_frames_mut(dest), audio::mix_frames(signal), 0, check)?;
            }
            if let Some(output) = bus.output {
                if key_readers[index] == 0 && self.mixes[output].is_none() {
                    // The first input can become the destination accumulator.
                    // Never move a buffer still observed as a post-effect key.
                    self.mixes[output] = self.mixes[index].take();
                    audio::reset_mix_layers(self.mixes[output].as_mut().ok_or("missing bus buffer")?);
                    continue;
                }
                ensure_mix(&mut self.mixes, output, self.plan.rate, self.plan.frames)?;
                let (destination, source) = destination_and_source(&mut self.mixes, output, index)?;
                send::primary(audio::mix_frames_mut(destination), audio::mix_frames(source), check)?;
                // Keep only keys with pending consumers. Their source has
                // already routed, so no consumer can need a released buffer.
                if key_readers[index] == 0 { let _ = self.mixes[index].take(); }
            }
        }
        self.mixes[0].take().ok_or("missing master bus")
    }
}

// Blocks own all effect chains for this request. They are never reopened at
// a segment boundary. Q20 buffers are current-block only; an upstream block
// is available to both its route destination and keyed effects.

pub(crate) struct StreamGraph {
    plan: Plan,
    buffers: Vec<Option<audio::Mix>>,
    effects: Vec<Option<effects::Chain>>,
    next: usize,
    capacity: usize,
}

impl StreamGraph {
    pub(crate) fn new(mut plan: Plan, capacity: usize) -> Result<Self, &'static str> {
        if capacity == 0 || capacity > effects::MAX_BLOCK_FRAMES {
            return Err("invalid stream block capacity");
        }
        let mut buffers = Vec::with_capacity(plan.buses.len());
        let mut chains = Vec::with_capacity(plan.buses.len());
        for bus in &mut plan.buses {
            buffers.push(Some(audio::mixer(plan.rate, capacity)?));
            chains.push(if bus.process { Some(bind_chain(bus, plan.rate, &plan.rooms)?) } else { None });
        }
        Ok(Self { plan, buffers, effects: chains, next: 0, capacity })
    }

    pub(crate) fn advance(
        &mut self, frames: usize, check: &impl Fn() -> Result<(), &'static str>,
        fill: impl FnOnce(&mut [Option<audio::Mix>]) -> Result<(), &'static str>,
        emit: impl FnOnce(&[Option<audio::Mix>], usize) -> Result<(), &'static str>,
    ) -> Result<(), &'static str> {
        check()?;
        if frames == 0 || frames > self.capacity || frames > self.plan.frames - self.next {
            return Err("invalid stream block frame count");
        }
        for buffer in &mut self.buffers {
            let mix = buffer.as_mut().ok_or("missing stream bus")?;
            audio::reset_mix_layers(mix);
            audio::mix_frames_mut(mix)[..frames].fill((0, 0));
        }
        fill(&mut self.buffers)?;
        for index in &self.plan.order {
            check()?;
            let i = *index;
            let bus = &mut self.plan.buses[i];
            if let Some(chain) = &mut self.effects[i] {
                if let Some(key) = bus.key {
                    let (signal, keyed) = destination_and_source(&mut self.buffers, i, key)?;
                    chain.process(&mut audio::mix_frames_mut(signal)[..frames], Some(&audio::mix_frames(keyed)[..frames]))?;
                } else {
                    let signal = self.buffers[i].as_mut().ok_or("missing stream bus")?;
                    chain.process(&mut audio::mix_frames_mut(signal)[..frames], None)?;
                }
            }
            for edge in &mut bus.sends {
                let (dest, signal) = destination_and_source(&mut self.buffers, edge.target, i)?;
                edge.apply(&mut audio::mix_frames_mut(dest)[..frames],
                    &audio::mix_frames(signal)[..frames], self.next, check)?;
            }
            if let Some(target) = bus.output {
                let (next, current) = destination_and_source(&mut self.buffers, target, i)?;
                send::primary(&mut audio::mix_frames_mut(next)[..frames],
                    &audio::mix_frames(current)[..frames], check)?;
            }
        }
        check()?;
        // All buffers now contain their actual authored, post-effect output.
        // Sending a bus into its parent adds to the parent, not to the child.
        // A sink can observe selected taps without changing any signal routes.
        emit(&self.buffers, frames)?;
        self.next += frames;
        Ok(())
    }
}
