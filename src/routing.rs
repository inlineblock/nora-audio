// Recipe-level bus declarations and effect specs; no audio storage here.
use crate::audio::MAX_FRAMES;
use crate::room;
use crate::effects::{self, Effect, CompressorSettings, GateSettings, GainPoint};

pub(crate) const DENSE_BUSES: usize = 16;
// Stream bus storage: one signed 64-bit pair per frame in an 8 MiB working set.
pub(crate) const MAX_BUSES: usize = (8 * 1024 * 1024) / (effects::MAX_BLOCK_FRAMES * 16);
const MAX_CURVES: usize = 16;
const BLEND_Q: u64 = 1_048_576;


pub(crate) struct Curve {
    name: String,
    points: Vec<GainPoint>,
}


pub(crate) struct GainTransition {
    points: Vec<GainPoint>,
    pub(crate) start: usize,
    pub(crate) end: usize,
    rising: bool,
}

impl GainTransition {
    pub(crate) fn validate(&self, mix_frames: usize) -> Result<(), &'static str> {
        if self.start >= self.end || self.end >= mix_frames {
            return Err("gain transition must satisfy 0 <= START < END < mix frames");
        }
        Ok(())
    }

    // Share is quantized once; the other side subtracts exactly this share
    // from the base. Both sides use the ordinary linear knot interpolation.
    fn bind(&self) -> Result<Effect, &'static str> {
        let mut result = Vec::with_capacity(self.points.len());
        for point in &self.points {
            let raised = if point.frame <= self.start { 0 }
                else if point.frame >= self.end { point.gain_milli }
                else {
                    let t = (point.frame - self.start) as u64 * BLEND_Q / (self.end - self.start) as u64;
                    let square = (t * t + BLEND_Q / 2) / BLEND_Q;
                    let cube = (square * t + BLEND_Q / 2) / BLEND_Q;
                    let blend = ((cube * (10 * BLEND_Q + 6 * square - 15 * t) + BLEND_Q / 2) / BLEND_Q).min(BLEND_Q);
                    ((point.gain_milli as u64 * blend + BLEND_Q / 2) / BLEND_Q) as u32
                };
            let gain_milli = if self.rising { raised } else { point.gain_milli - raised };
            result.push(GainPoint { frame: point.frame, gain_milli });
        }
        effects::gain_automation(&result)
    }
}


pub(crate) enum EffectSpec {
    LowPass(f64, f64),
    HighPass(f64, f64),
    Peaking(f64, f64, f64),
    Drive(f64, f64, u32),
    Gain(Vec<GainPoint>),
    Width(u32),
    WidthCurve(Vec<GainPoint>),
    GainTransition(GainTransition),
    Compressor(CompressorSettings, Option<String>),
    Gate(GateSettings, Option<String>),
    Limiter(f64, u32),
    Room(room::Spec),
}

impl EffectSpec {
    pub(crate) fn bind(&self, rate: u32) -> Result<Effect, &'static str> {
        match self {
            EffectSpec::LowPass(frequency, q) => effects::low_pass(rate, *frequency, *q),
            EffectSpec::HighPass(frequency, q) => effects::high_pass(rate, *frequency, *q),
            EffectSpec::Peaking(frequency, q, db) => effects::peaking_eq(rate, *frequency, *q, *db),
            EffectSpec::Drive(boost, trim, wet) => effects::drive(*boost, *trim, *wet),
            EffectSpec::Gain(points) => effects::gain_automation(points),
            EffectSpec::Width(milli) => effects::stereo_width(*milli),
            EffectSpec::WidthCurve(points) => effects::stereo_width_curve(points),
            EffectSpec::GainTransition(transition) => transition.bind(),
            EffectSpec::Compressor(settings, _) => effects::compressor(settings),
            EffectSpec::Gate(settings, _) => effects::noise_gate(settings),
            EffectSpec::Limiter(ceiling, release) => effects::sample_peak_limiter(*ceiling, *release),
            EffectSpec::Room(_) => Err("room effects bind after impulse admission"),
        }
    }

    pub(crate) fn key_bus(&self) -> Option<&str> {
        match self {
            EffectSpec::Compressor(_, Some(name)) | EffectSpec::Gate(_, Some(name)) => Some(name.as_str()),
            _ => None,
        }
    }
}


pub(crate) struct Bus {
    pub(crate) name: String,
    pub(crate) output_name: Option<String>,
    pub(crate) effects: Vec<EffectSpec>,
    pub(crate) sends: Vec<crate::send::Authored>,
}

pub(crate) fn new() -> Vec<Bus> {
    let mut buses = Vec::new();
    buses.push(Bus { name: "master".to_string(), output_name: None, effects: Vec::new(), sends: Vec::new() });
    buses
}

fn valid_bus_name(name: &str) -> bool {
    !name.is_empty() && name.len() <= 32
        && name.as_bytes().iter().all(|value| value.is_ascii_alphanumeric() || *value == b'_' || *value == b'-')
}

pub(crate) fn find(buses: &[Bus], name: &str) -> Option<usize> {
    for (index, bus) in buses.iter().enumerate() {
        if bus.name.as_str() == name { return Some(index); }
    }
    None
}

pub(crate) fn add_bus(buses: &mut Vec<Bus>, words: &[&str], max_buses: usize) -> Result<(), &'static str> {
    if words.len() != 3 { return Err("expected bus NAME OUTPUT_BUS"); }
    let name = words[1];
    let output = words[2];
    if !valid_bus_name(name) || !valid_bus_name(output) {
        return Err("bus names use 1..32 ASCII letters, digits, underscore or hyphen");
    }
    if buses.len() >= max_buses {
        return Err(if max_buses == DENSE_BUSES { "bus limit is 16 including master" }
                   else { "bus buffers exceed stream working set" });
    }
    if find(buses, name).is_some() { return Err("duplicate or reserved bus name"); }
    if name == output { return Err("bus cannot route to itself"); }
    buses.push(Bus { name: name.to_string(), output_name: Some(output.to_string()), effects: Vec::new(), sends: Vec::new() });
    Ok(())
}

fn real(word: &str) -> Result<f64, &'static str> {
    let value = word.parse::<f64>().map_err(|_| "expected a finite effect number")?;
    if !value.is_finite() { return Err("expected a finite effect number"); }
    Ok(value)
}

fn frames(word: &str) -> Result<u32, &'static str> {
    let count = word.parse::<u32>().map_err(|_| "expected nonnegative effect frames")?;
    if count as usize > MAX_FRAMES { return Err("effect frame count exceeds timeline limit"); }
    Ok(count)
}

fn gain_points(words: &[&str], mix_frames: usize) -> Result<Vec<GainPoint>, &'static str> {
    resolved_points(words,mix_frames,false,|word|Ok(frames(word)? as u64))
}

fn resolved_points(
    words: &[&str], mix_frames: usize, musical: bool,
    mut resolve: impl FnMut(&str) -> Result<u64,&'static str>,
) -> Result<Vec<GainPoint>, &'static str> {
    let token=if musical { "expected curve TICK:MILLI" } else { "expected gain FRAME:MILLI" };
    if words.is_empty() || words.len() > effects::MAX_GAIN_POINTS {
        return Err(if musical { "curve requires 1..1024 TICK:MILLI points" }
                   else { "gain requires 1..1024 FRAME:MILLI points" });
    }
    let mut points = Vec::with_capacity(words.len());
    for word in words {
        let mut parts = word.split(':');
        let frame = resolve(parts.next().ok_or(token)?)?;
        let gain = parts.next().ok_or(token)?.parse::<u32>().map_err(|_| "invalid gain milli")?;
        if parts.next().is_some() { return Err(token); }
        if frame >= mix_frames as u64 { return Err(if musical { "curve tick maps outside mix" } else { "gain point lies outside mix" }); }
        if musical && points.last().map_or(false, |prior: &GainPoint| prior.frame as u64>=frame) {
            return Err("curve ticks must map to strictly increasing mix frames; increase knot spacing");
        }
        points.push(GainPoint { frame:frame as usize, gain_milli:gain });
    }
    Ok(points)
}

pub(crate) fn add_send(
    buses: &mut [Bus], curves: &[Curve], words: &[&str], remaining: &mut usize,
) -> Result<(), &'static str> {
    if !(words.len() == 4 || words.len() == 5) {
        return Err("expected send SOURCE RETURN GAIN_MILLI [curve=NAME]");
    }
    let source = find(buses, words[1]).ok_or("unknown send source bus")?;
    let target = find(buses, words[2]).ok_or("unknown send return bus")?;
    if source == 0 || source == target || buses[source].output_name.as_deref() == Some(words[2]) {
        return Err("send needs a distinct source and return beyond the primary route");
    }
    if buses[source].sends.iter().any(|s| s.target == target) { return Err("duplicate send route"); }
    let milli = words[3].parse::<u32>().ok().filter(|v| *v <= 4000).ok_or("send gain must be 0..4000 milli")?;
    let points = if let Some(option) = words.get(4) {
        let name = option.strip_prefix("curve=").ok_or("expected send curve=NAME")?;
        let curve = curves.iter().find(|c| c.name.as_str() == name).ok_or("unknown send curve; define it before use")?;
        if curve.points.iter().any(|point| point.gain_milli > 1000) { return Err("send curve values must be 0..1000"); }
        Some(curve.points.as_slice())
    } else { None };
    let active = crate::send::Authored::active(milli, points);
    let retained = if active { points } else { None };
    let bytes = crate::send::Authored::storage(retained);
    if bytes > *remaining { return Err("send controls exceed the shared graph state budget"); }
    *remaining -= bytes;
    buses[source].sends.push(crate::send::Authored { target, milli: if active { milli } else { 0 },
        points: retained.map(|p| p.to_vec()) });
    Ok(())
}

fn curve_name<'a>(curves: &[Curve], words: &[&'a str], musical: bool) -> Result<&'a str,&'static str> {
    if words.len() < (if musical { 4 } else { 3 }) || !valid_bus_name(words[1]) {
        return Err(if musical { "expected curve NAME unit=tick TICK:MILLI... using a 1..32 character name" }
                   else { "expected curve NAME FRAME:MILLI... using a 1..32 character name" });
    }
    let name=words[1];
    if curves.len() >= MAX_CURVES || curves.iter().any(|curve| curve.name.as_str()==name) {
        return Err("duplicate curve name or curve limit reached");
    }
    Ok(name)
}

fn store_curve(curves: &mut Vec<Curve>, name: &str, points: Vec<GainPoint>) -> Result<(),&'static str> {
    // Validate even unused definitions so diagnostics don't depend on routing.
    let _ = effects::gain_automation(&points)?;
    curves.push(Curve { name:name.to_string(), points });
    Ok(())
}

pub(crate) fn add_curve(curves: &mut Vec<Curve>, words: &[&str], mix_frames: usize) -> Result<(), &'static str> {
    let name=curve_name(curves,words,false)?;
    store_curve(curves,name,gain_points(&words[2..],mix_frames)?)
}

pub(crate) fn add_tick_curve(
    curves: &mut Vec<Curve>, words: &[&str], mix_frames: usize,
    resolve: impl FnMut(&str) -> Result<u64,&'static str>,
) -> Result<(),&'static str> {
    let name=curve_name(curves,words,true)?;
    // Lower once. Sending, gain, wet, presets, and the renderer receive
    // their normal frame-indexed knots; no per-block or per-voice conversion.
    store_curve(curves,name,resolved_points(&words[3..],mix_frames,true,resolve)?)
}

fn curve_effect(curves: &[Curve], words: &[&str], mix_frames: usize) -> Result<EffectSpec, &'static str> {
    if words.len() != 1 && words.len() != 4 {
        return Err("expected gain_curve NAME [rise|fall START_FRAME END_FRAME]");
    }
    let curve = curves.iter().find(|curve| curve.name.as_str() == words[0])
        .ok_or("unknown gain curve; define it before use")?;
    let mut points = Vec::with_capacity(curve.points.len());
    for point in &curve.points {
        points.push(GainPoint { frame: point.frame, gain_milli: point.gain_milli });
    }
    if words.len() == 1 { return Ok(EffectSpec::Gain(points)); }
    let rising = match words[1] {
        "rise" => true, "fall" => false, _ => return Err("gain curve direction must be rise or fall"),
    };
    let transition = GainTransition { points, start: frames(words[2])? as usize,
                                     end: frames(words[3])? as usize, rising };
    transition.validate(mix_frames)?;
    Ok(EffectSpec::GainTransition(transition))
}

fn compressor(words: &[&str]) -> Result<EffectSpec, &'static str> {
    if words.len() < 5 || words.len() > 6 {
        return Err("expected compressor DBFS RATIO ATTACK_FRAMES RELEASE_FRAMES MAKEUP_DB [key=BUS]");
    }
    let key = dynamics_key(words.get(5).copied(), "expected compressor key=BUS", "invalid compressor key bus name")?;
    let settings = CompressorSettings {
        threshold_dbfs: real(words[0])?,
        ratio: real(words[1])?,
        attack_frames: frames(words[2])?,
        release_frames: frames(words[3])?,
        makeup_db: real(words[4])?,
        use_sidechain: key.is_some(),
    };
    Ok(EffectSpec::Compressor(settings, key))
}

fn dynamics_key(word: Option<&str>, expected: &'static str, invalid_name: &'static str)
    -> Result<Option<String>, &'static str> {
    let Some(word) = word else { return Ok(None); };
    let name = word.strip_prefix("key=").ok_or(expected)?;
    if !valid_bus_name(name) { return Err(invalid_name); }
    Ok(Some(name.to_string()))
}

fn gate(words: &[&str]) -> Result<EffectSpec, &'static str> {
    if words.len() < 6 || words.len() > 7 {
        return Err("expected gate OPEN_DBFS CLOSE_DBFS ATTACK HOLD RELEASE FLOOR_MILLI [key=BUS]");
    }
    let key = dynamics_key(words.get(6).copied(), "expected gate key=BUS", "invalid gate key bus name")?;
    let floor = words[5].parse::<u32>().map_err(|_| "gate floor must be 0..1000 milli")?;
    Ok(EffectSpec::Gate(GateSettings {
        open_dbfs: real(words[0])?, close_dbfs: real(words[1])?,
        attack_frames: frames(words[2])?, hold_frames: frames(words[3])?, release_frames: frames(words[4])?,
        floor_milli: floor, use_sidechain: key.is_some(),
    }, key))
}

fn reverb(words: &[&str]) -> Result<EffectSpec, &'static str> {
    if words.len() < 3 || words.len() > 4 {
        return Err("expected reverb ASSET.wav DRY WET [out=IMPULSE_FRAMES]");
    }
    let out = if words.len() == 4 {
        if !words[3].starts_with("out=") { return Err("expected reverb out=IMPULSE_FRAMES"); }
        let stop = words[3].get(4..).ok_or("invalid reverb out")?;
        Some(frames(stop)? as usize)
    } else { None };
    Ok(EffectSpec::Room(room::Spec::Reverb {
        path: words[0].to_string(),
        out,
        dry: real(words[1])?,
        wet: real(words[2])?,
    }))
}

fn spatial(words: &[&str]) -> Result<EffectSpec, &'static str> {
    if words.len() < 2 || words.len() > 3 || (words.len() == 3 && words[2] != "propagation") {
        return Err("expected spatial PAN DISTANCE_M [propagation]");
    }
    Ok(EffectSpec::Room(room::Spec::Spatial {
        pan: real(words[0])?,
        distance: real(words[1])?,
        propagation: words.len() == 3,
    }))
}

fn wet_curve(curves: &[Curve], option: Option<&&str>, missing: &'static str, range: &'static str)
    -> Result<Option<Vec<GainPoint>>, &'static str> {
    let Some(option) = option else { return Ok(None); };
    let name = option.strip_prefix("wet_curve=").ok_or("expected wet_curve=NAME")?;
    let curve = curves.iter().find(|c| c.name.as_str() == name).ok_or(missing)?;
    if curve.points.iter().any(|p| p.gain_milli > 1000) { return Err(range); }
    Ok(Some(curve.points.clone()))
}

pub(crate) fn add_effect(
    buses: &mut [Bus], curves: &[Curve], words: &[&str], mix_frames: usize,
) -> Result<(), &'static str> {
    if words.len() < 3 { return Err("expected effect BUS KIND [parameters]"); }
    let index = find(buses, words[1]).ok_or("define an effect's bus before using it")?;
    let effects = &mut buses[index].effects;
    if effects.len() >= effects::MAX_EFFECTS { return Err("too many effects on one bus"); }
    let arguments = &words[3..];
    let effect = match words[2] {
        "lowpass" if arguments.len() == 2 => EffectSpec::LowPass(real(arguments[0])?, real(arguments[1])?),
        "lowpass" if arguments.len() == 4 => {
            let name=arguments[3].strip_prefix("cutoff_curve=").ok_or("expected cutoff_curve=NAME")?;
            let points=curves.iter().find(|curve|curve.name.as_str()==name)
                .ok_or("unknown lowpass cutoff curve; define it before use")?;
            if points.points.iter().any(|p|p.gain_milli>1000) {return Err("lowpass cutoff curve values must be 0..1000");}
            EffectSpec::Room(room::Spec::Cutoff(crate::cutoff::Settings {
                low:real(arguments[0])?, high:real(arguments[2])?, q:real(arguments[1])?, points:points.points.clone(),
            }))
        },
        "highpass" if arguments.len() == 2 => EffectSpec::HighPass(real(arguments[0])?, real(arguments[1])?),
        "eq" if arguments.len() == 3 => EffectSpec::Peaking(real(arguments[0])?, real(arguments[1])?, real(arguments[2])?),
        "drive" if arguments.len() == 3 => EffectSpec::Drive(real(arguments[0])?, real(arguments[1])?,
            arguments[2].parse::<u32>().map_err(|_| "drive wet mix must be an integer 0..1000")?),
        "gain" => EffectSpec::Gain(gain_points(arguments, mix_frames)?),
        "gain_curve" => curve_effect(curves, arguments, mix_frames)?,
        "width" if arguments.len()==1 => {
            if let Some(name)=arguments[0].strip_prefix("curve=") {
                let curve=curves.iter().find(|c|c.name.as_str()==name)
                    .ok_or("unknown stereo width curve; define it before use")?;
                EffectSpec::WidthCurve(curve.points.clone())
            } else {
                let milli=arguments[0].parse::<u32>().ok().filter(|v|*v<=4000)
                    .ok_or("stereo width must be 0..4000 milli or curve=NAME")?;
                EffectSpec::Width(milli)
            }
        },
        "compressor" => compressor(arguments)?,
        "gate" => gate(arguments)?,
        "reverb" => reverb(arguments)?,
        "delay" if arguments.len() == 2 => EffectSpec::Room(room::Spec::Delay {
            left: real(arguments[0])?,
            right: real(arguments[1])?,
        }),
        "moddelay" if arguments.len() == 6 || arguments.len() == 7 => {
            let wet_curve = wet_curve(curves, arguments.get(6),"unknown moddelay wet curve; define it before use",
                "moddelay wet curve values must be 0..1000")?;
            let value = |i: usize| arguments[i].parse::<u32>().map_err(|_| "moddelay requires integer values");
            let feedback_milli = arguments[3].parse::<i32>().map_err(|_| "moddelay feedback must be an integer")?;
            EffectSpec::Room(room::Spec::Modulated(crate::moddelay::Settings {
                center_us: value(0)?, depth_us: value(1)?, rate_mhz: value(2)?, feedback_milli,
                wet_milli: value(4)?, spread_deg: value(5)?, wet_curve,
            }))
        }
        "phaser" if arguments.len() == 5 || arguments.len() == 6 => {
            let wet_curve = wet_curve(curves,arguments.get(5),"unknown phaser wet curve; define it before use",
                "phaser wet curve values must be 0..1000")?;
            let value = |i: usize| arguments[i].parse::<u32>().map_err(|_| "phaser rate, wet and stereo spread must be integers");
            EffectSpec::Room(room::Spec::Phaser(crate::phaser::Settings {
                low_hz: real(arguments[0])?, high_hz: real(arguments[1])?, rate_mhz: value(2)?,
                wet_milli: value(3)?, spread_deg: value(4)?, wet_curve,
            }))
        }
        "spatial" => spatial(arguments)?,
        "limiter" if arguments.len() == 2 => EffectSpec::Limiter(real(arguments[0])?, frames(arguments[1])?),
        _ => return Err("expected lowpass HZ Q [HIGH_HZ cutoff_curve=NAME], highpass HZ Q, eq HZ Q DB, drive BOOST_DB TRIM_DB WET_MILLI, gain FRAME:MILLI..., gain_curve NAME [rise|fall START END], width MILLI|curve=NAME, compressor DBFS RATIO ATTACK RELEASE MAKEUP [key=BUS], gate OPEN_DBFS CLOSE_DBFS ATTACK HOLD RELEASE FLOOR_MILLI [key=BUS], limiter DBFS RELEASE, reverb ASSET.wav DRY WET [out=FRAMES], delay LEFT_FRAMES RIGHT_FRAMES, moddelay CENTER_US DEPTH_US RATE_MHZ FEEDBACK_MILLI WET_MILLI SPREAD_DEG [wet_curve=NAME], phaser LOW_HZ HIGH_HZ RATE_MHZ WET_MILLI SPREAD_DEG [wet_curve=NAME], or spatial PAN DISTANCE_M [propagation]"),
    };
    effects.push(effect);
    Ok(())
}
