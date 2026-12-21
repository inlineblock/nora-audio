// A bounded, scoped question to the canonical renderer, never a second mixer.
// A/B owns one parsed score and one captured WAV set for both arms. All taps
// are the actual post-rack graph buffers; none is inferred from scheduling.
use super::{Json, Ticket, MAX_RECIPE, quoted, report};
use crate::{audio::SampleSource, file_open, library, master, preflight, recipe, render_budget,
    routing, stream, wave, wavetable_source};
use std::collections::BTreeMap;
use std::io::Read;
use std::path::Path;
use std::time::{Duration, Instant};

pub(super) const FIELDS:&[&str]=&["recipe_file","revision","start_frame","frame_count","taps","mute"];
pub(super) const TOOL:&str=r#"{"name":"nora_diagnose","description":"Measure an exact short interval of a versioned local recipe from its canonical prefix: actual master/post-rack taps, optionally measure the master difference after muting one ordinary layer in memory. No edits or files. See docs/diagnose.md.","inputSchema":{"type":"object","required":["recipe_file","revision","start_frame","frame_count"],"properties":{"recipe_file":{"type":"string","maxLength":96},"revision":{"type":"string","pattern":"^[0-9a-f]{16}$"},"start_frame":{"type":"integer","minimum":0},"frame_count":{"type":"integer","minimum":1,"maximum":960000},"taps":{"type":"array","maxItems":3,"uniqueItems":true,"items":{"type":"string","maxLength":32},"description":"Additional post-rack bus names; master is always included."},"mute":{"type":"object","required":["line","asset"],"properties":{"line":{"type":"integer","minimum":1},"asset":{"type":"string","maxLength":96}},"additionalProperties":false}},"additionalProperties":false},"annotations":{"readOnlyHint":true,"destructiveHint":false,"openWorldHint":false}}"#;

const MAX_PREFIX_SECONDS:usize=212;
const MAX_OUTPUT_SECONDS:usize=10;
const MAX_WORK:usize=1_000_000_000;
const WAV_BYTES:usize=12*1024*1024;
const ONE_WAV_BYTES:usize=6*1024*1024;
const SAME_REQUEST_TIME:Duration=Duration::from_secs(20);
const MAX_TAPS:usize=4;
type Pair=(i64,i64);

fn versioned(root:&Path,name:&str,cap:usize,check:&impl Fn()->Result<(),&'static str>)
    ->Result<(Vec<u8>,u64),&'static str>{
    // Share descriptor, scope, ctime/inode and read-extent verification with
    // library edits. The returned bytes are private, owned and never reopened
    // for a different arm. This revision is a version token, not authorization.
    let (bytes,_,revision)=library::read_versioned_source(root,name,cap,|file,h|{
        let mut raw=Vec::new();
        let mut input=file.take(cap as u64+1);
        let mut block=[0u8;64*1024];
        loop{
            check()?;
            let n=input.read(&mut block).map_err(|_|"cannot read scoped diagnosis source")?;
            if n==0{break;}
            if n>cap-raw.len(){return Err("diagnosis snapshot exceeds its byte limit");}
            *h=library::digest_more(*h,&block[..n]);
            raw.extend_from_slice(&block[..n]);
        }
        check()?;
        Ok(raw)
    })?;
    Ok((bytes,revision))
}

#[derive(Clone,Copy)]
struct Shape{rate:u32,channels:u16,frames:usize,encoded:usize,decoded:usize}
impl Shape{
    fn layout(self)->preflight::AssetLayout{
        preflight::AssetLayout {rate:self.rate,channels:self.channels,frames:self.frames,
            next_input_bytes:self.encoded,decoded_bytes:self.decoded,window_width:0,flac_index_bytes:0}
    }
}

fn first_plan(script:&recipe::Recipe,assets:&Path,limits:&preflight::Limits,work:usize,
    check:&impl Fn()->Result<(),&'static str>)
    ->Result<(preflight::Plan,Vec<stream::Source>,BTreeMap<String,Shape>),&'static str>{
    let mut sources=Vec::new();
    let mut shapes=BTreeMap::new();
    let ready=preflight::prepare(script,limits,wavetable_source::Bank::empty(),work,check,
        |name,left,resident|{
            if !file_open::wav_name(name){
                return Err("diagnosis currently supports bounded scoped WAV sources, not FLAC");
            }
            let (raw,_)=versioned(assets,name,*left,check)?;
            let layout=wave::layout(&raw)?;
            let decoded=master::decoded_bytes(layout.sample_bytes,&layout.format);
            if decoded>resident{return Err("diagnosis exceeds its captured WAV memory budget");}
            let clip=master::decode_payload(&raw[layout.offset..layout.offset+layout.sample_bytes],&layout,false)?;
            let shape=Shape{rate:clip.rate(),channels:clip.channels(),frames:layout.frames(),
                            encoded:raw.len(),decoded};
            sources.push(stream::Source::Cached(clip));
            shapes.insert(name.to_owned(),shape);
            check()?;
            Ok(shape.layout())
        }).map_err(|e|e.reason)?;
    Ok((ready,sources,shapes))
}

fn selected_taps(args:&Json,script:&recipe::Recipe)->Result<Vec<usize>,&'static str>{
    let mut result=vec![0];
    if let Some(v)=args.get("taps"){
        let Json::Array(items)=v else{return Err("diagnosis taps must be an array");};
        if items.len()>=MAX_TAPS{return Err("diagnosis has too many taps");}
        for item in items{
            let name=item.string().ok_or("diagnosis tap must be a bus name")?;
            let index=routing::find(&script.buses,name).ok_or("unknown diagnosis tap")?;
            if result.contains(&index){return Err("diagnosis taps must be distinct; master is implicit");}
            result.push(index);
        }
    }
    Ok(result)
}

fn suspect(args:&Json,script:&recipe::Recipe,text:&str)->Result<Option<usize>,&'static str>{
    let Some(mute)=args.get("mute") else{return Ok(None);};
    if !mute.only(&["line","asset"]){return Err("diagnosis mute needs exactly a line and asset");}
    let line=mute.frame("line").filter(|&n|n>0).ok_or("diagnosis mute needs a positive source line")?;
    let asset=mute.field("asset").filter(|&n|file_open::wav_name(n))
        .ok_or("diagnosis mute needs an exact scoped WAV basename")?;
    if text.lines().nth(line-1).and_then(|s|s.split_whitespace().next())!=Some("layer"){
        return Err("diagnosis mute needs an ordinary authored layer line");
    }
    let mut candidates=script.layers.iter().enumerate().filter(|(_,l)|l.line==line && l.path==asset);
    let (index,layer)=candidates.next().ok_or("diagnosis mute source identity does not match")?;
    if candidates.next().is_some() || layer.note.is_some() || layer.gain==0{
        return Err("diagnosis mute needs one nonzero ordinary layer");
    }
    if layer.anchor.is_some() || layer.transition_source_rate.is_some() ||
        layer.from_previous || layer.required_end.is_some(){
        return Err("diagnosis mute does not support anchored, protected or crossfaded layers");
    }
    Ok(Some(index))
}

#[derive(Clone,Copy,Default)]
struct Signal { peak:u128,count:usize,first:Option<usize>,last:Option<usize> }
impl Signal{
    fn sample(&mut self,at:usize,peak:u128){
        self.peak=self.peak.max(peak);
        if peak!=0{
            self.count+=1;
            if self.first.is_none(){self.first=Some(at);}
            self.last=Some(at+1);
        }
    }
    fn render(&self)->String{
        fn n(n:Option<usize>)->String{n.map_or("null".to_string(),|x|x.to_string())}
        // Q20 peaks may exceed an exact JSON/JavaScript integer. Counts and
        // coordinates are safely small; only the codes travel as a string.
        format!(r#"{{"peak_q20":"{}","nonzero_frames":{},"first_frame":{},"last_frame_exclusive":{}}}"#,
            self.peak,self.count,n(self.first),n(self.last))
    }
}
fn amplitude((l,r):Pair)->u128{l.unsigned_abs().max(r.unsigned_abs()) as u128}
fn difference((a,b):Pair,(c,d):Pair)->u128{
    (i128::from(a)-i128::from(c)).unsigned_abs().max((i128::from(b)-i128::from(d)).unsigned_abs())
}

pub(super) fn run(assets:&Path,args:&Json,ticket:&Ticket)->Result<String,&'static str>{
    let clock=Instant::now();
    let deadline=render_budget::Deadline::start()?;
    let check=||{
        ticket.check()?;
        deadline.check()?;
        if clock.elapsed()>=SAME_REQUEST_TIME{return Err("diagnosis exceeded its cooperative time limit");}
        Ok(())
    };
    check()?;
    let name=args.field("recipe_file").filter(|&s|file_open::scoped_name(s,".nora"))
        .ok_or("diagnosis needs a scoped .nora basename")?;
    let start=args.frame("start_frame").ok_or("diagnosis needs start_frame")?;
    let count=args.frame("frame_count").ok_or("diagnosis needs frame_count")?;
    let (body,revision)=versioned(assets,name,MAX_RECIPE,&check)?;
    library::checked_digest(args,revision)?;
    let text=library::source(&body)?;
    let script=recipe::parse_stream(text,assets).map_err(|e|e.reason)?;
    check()?;
    let span=stream::DiagnosticSpan::new(&script,start,count,MAX_PREFIX_SECONDS*script.rate as usize,
                                        MAX_OUTPUT_SECONDS*script.rate as usize)?;
    let taps=selected_taps(args,&script)?;
    let suspect=suspect(args,&script,text)?;
    if script.layers.iter().any(|l|l.note.as_ref().and_then(|n|n.synth.as_ref())
        .and_then(|s|s.prepared_source()).is_some()){
        return Err("diagnosis does not yet support mapped wavetable or granular recordings");
    }
    let arms=if suspect.is_some(){2}else{1};
    let limits=preflight::Limits{asset_bytes:ONE_WAV_BYTES,job_bytes:WAV_BYTES,decoded_bytes:WAV_BYTES};
    let per_arm=render_budget::job_limit()?.min(MAX_WORK)/arms;
    let (base,mut sources,shapes)=first_plan(&script,assets,&limits,per_arm,&check)?;
    if let Some(i)=suspect{
        if base.graph.diagnosis_reaches_key(script.layers[i].bus){
            return Err("diagnosis mute would alter an explicit sidechain key");
        }
    }
    let per_plan=base.work.weighted_units;
    let work=per_plan.checked_mul(arms).ok_or("diagnosis work overflow")?;
    let _lease=render_budget::reserve(work)?;
    let source_order=base.names.clone();
    let mut rows=[Signal::default();MAX_TAPS];
    let mut seen=[0usize;MAX_TAPS];
    let mut master_a=Vec::with_capacity(if suspect.is_some(){count}else{0});
    stream::diagnose_range(&script,base,&mut sources,&span,&taps,None,&check,|sink,first,frames|{
        if first!=start+seen[sink]{return Err("noncontiguous diagnosis tap output");}
        seen[sink]+=frames.len();
        for (j,&frame) in frames.iter().enumerate(){rows[sink].sample(first+j,amplitude(frame));}
        if sink==0 && suspect.is_some(){master_a.extend_from_slice(frames);}
        Ok(())
    })?;
    if seen[..taps.len()].iter().any(|&n|n!=count){return Err("incomplete diagnosis tap output");}

    let contrast=if let Some(index)=suspect{
        let draft=preflight::prepare(&script,&limits,wavetable_source::Bank::empty(),per_arm,&check,
            |name,_,_|shapes.get(name).map(|s|s.layout()).ok_or("diagnosis input plan changed"))
            .map_err(|e|e.reason)?;
        if draft.names!=source_order || draft.work.weighted_units!=per_plan || master_a.len()!=count{
            return Err("diagnosis could not reuse its exact captured plan");
        }
        let mut b=Signal::default();
        let mut delta=Signal::default();
        let mut compared=0usize;
        stream::diagnose_range(&script,draft,&mut sources,&span,&[0],Some(index),&check,|_,first,frames|{
            if first!=start+compared || frames.len()>master_a.len()-compared{
                return Err("noncontiguous diagnosis comparison");
            }
            for (j,(&a,&other)) in master_a[compared..compared+frames.len()].iter().zip(frames).enumerate(){
                b.sample(first+j,amplitude(other));
                delta.sample(first+j,difference(a,other));
            }
            compared+=frames.len();
            Ok(())
        })?;
        if compared!=count{return Err("incomplete diagnosis comparison");}
        let layer=&script.layers[index];
        format!(r#","comparison":{{"edit":{{"kind":"mute_direct_layer","line":{},"asset":{},"bus":{},"from_gain_milli":{},"to_gain_milli":0}},"muted_master":{},"master_difference":{},"other_authored_controls_unchanged":true}}"#,
            layer.line,quoted(&layer.path),quoted(&script.buses[layer.bus].name),layer.gain,b.render(),delta.render())
    }else{String::new()};
    // Do not publish a result labelled with a recipe superseded during this request.
    // Dependencies were captured once; their later paths are not read by either arm.
    let (after,after_revision)=versioned(assets,name,MAX_RECIPE,&check)?;
    if after!=body || after_revision!=revision{return Err("recipe changed during diagnosis; read its current revision");}
    let measured=taps.iter().enumerate().map(|(i,&bus)|format!(r#"{{"bus":{},"signal":{}}}"#,
        quoted(&script.buses[bus].name),rows[i].render())).collect::<Vec<_>>().join(",");
    let info=format!(
        r#"{{"recipe_file":{},"revision":"{:016x}","rate":{},"start_frame":{},"frame_count":{},"through_frame_per_arm":{},"arms":{},"reserved_work_units":{},"captured_wav_sources":{},"taps":[{}]{}}}"#,
        quoted(name),revision,script.rate,start,count,span.through(),arms,work,shapes.len(),measured,contrast);
    Ok(report(&info))
}
