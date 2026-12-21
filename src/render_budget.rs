// Trusted process startup policy for the single canonical streaming renderer.
// No request or project controls these ceilings; no media-decode or memory cap is changed.
use std::{sync::{OnceLock,atomic::{AtomicUsize,Ordering}},time::{Duration,Instant}};

pub(crate) const STANDARD:usize=crate::stream::WORK_UNITS;
const ENV:&str="NORA_STREAM_RENDER_LIMITS";
const BAD:&str="invalid NORA_STREAM_RENDER_LIMITS: expected positive JOB_UNITS:PROCESS_UNITS:DEADLINE_MS with JOB_UNITS <= PROCESS_UNITS";

#[derive(Clone, Copy)]
struct Policy { job:usize, total:usize, wall:Option<Duration> }

impl Policy {
    fn standard()->Self{Self{job:STANDARD,total:STANDARD*2,wall:None}}

    fn read(text:&str)->Result<Self,&'static str>{
        if text.len()>72 || !text.bytes().all(|b|b.is_ascii_digit() || b==b':'){return Err(BAD);}
        let mut parts=text.split(':');
        let mut number=||parts.next().and_then(|s|s.parse::<usize>().ok()).filter(|&n|n>0).ok_or(BAD);
        let job=number()?;
        let total=number()?;
        let millis=number()?;
        if total<job || parts.next().is_some(){return Err(BAD);}
        let wall=Duration::from_millis(u64::try_from(millis).map_err(|_|BAD)?);
        if Instant::now().checked_add(wall).is_none(){return Err(BAD);}
        Ok(Self{job,total,wall:Some(wall)})
    }
}

struct Ledger { policy:Policy, live:AtomicUsize }

impl Ledger {
    fn new(policy:Policy)->Self{Self{policy,live:AtomicUsize::new(0)}}

    fn take(&self,work:usize)->Result<Lease<'_>,&'static str>{
        if work>self.policy.job{return Err("render exceeds weighted processing budget");}
        self.live.fetch_update(Ordering::AcqRel,Ordering::Acquire,|old|{
            old.checked_add(work).filter(|&next|next<=self.policy.total)
        }).map_err(|_|"render work capacity is reserved by another active job; retry later")?;
        Ok(Lease{ledger:self,work})
    }
}

pub(crate) struct Lease<'a> { ledger:&'a Ledger, work:usize }

impl Drop for Lease<'_>{
    fn drop(&mut self){self.ledger.live.fetch_sub(self.work,Ordering::Release);}
}

fn ledger()->Result<&'static Ledger,&'static str>{
    static VALUE:OnceLock<Result<Ledger,&'static str>>=OnceLock::new();
    VALUE.get_or_init(||match std::env::var(ENV){
        Ok(s)=>Policy::read(&s).map(Ledger::new),
        Err(std::env::VarError::NotPresent)=>Ok(Ledger::new(Policy::standard())),
        Err(_)=>Err(BAD),
    }).as_ref().map_err(|e|*e)
}

pub(crate) struct Deadline(Option<Instant>);

impl Deadline {
    pub(crate) fn start()->Result<Self,&'static str>{
        let wall=ledger()?.policy.wall;
        Ok(Self(match wall{
            Some(wall)=>Some(Instant::now().checked_add(wall).ok_or(BAD)?),
            None=>None,
        }))
    }

    pub(crate) fn check(&self)->Result<(),&'static str>{
        if self.0.map_or(false,|until|Instant::now()>=until){
            Err("stream render reached configured elapsed deadline")
        }else{Ok(())}
    }
}

pub(crate) fn job_limit()->Result<usize,&'static str>{Ok(ledger()?.policy.job)}
pub(crate) fn reserve(work:usize)->Result<Lease<'static>,&'static str>{ledger()?.take(work)}

pub(crate) fn report(total:usize)->Result<String,&'static str>{
    let policy=ledger()?.policy;
    Ok(policy.wall.map_or_else(String::new,|wall|
        format!(r#","weighted_work_units":{},"render_job_work_limit":{},"render_process_work_limit":{},"render_deadline_ms":{}"#,
            total,policy.job,policy.total,wall.as_millis())))
}

// Reachable only from the local native selftest. No timer or RPC parameter.
pub(crate) fn selftest_expired_deadline()->Deadline { Deadline(Some(Instant::now())) }

pub(crate) fn selftest()->Result<(),&'static str>{
    let p=Policy::read("110:170:12000")?;
    let l=Ledger::new(p);
    // At 111 on an empty ledger only the job bound can explain refusal.
    if !matches!(l.take(111),Err("render exceeds weighted processing budget")) ||
       l.live.load(Ordering::Acquire)!=0{
        return Err("render admission selftest did not enforce independent job limit");
    }
    drop(l.take(110)?); // exact inclusive boundary
    let a=l.take(100)?;
    let b=l.take(70)?; // independently fill the process bound
    if !matches!(l.take(1),Err("render work capacity is reserved by another active job; retry later")) ||
       l.live.load(Ordering::Acquire)!=170{
        return Err("render admission selftest did not enforce independent aggregate work");
    }
    drop(a);
    let c=l.take(100)?; // returned exactly one live reservation
    drop(b);
    drop(c);
    if l.live.load(Ordering::Acquire)!=0{return Err("render admission selftest leaked a reservation");}
    for s in ["0:170:12000","110:109:12000","110:170:0","1:2:3:4","-1:90:100","1:2:3\n"]{
        if Policy::read(s).is_ok(){return Err("render admission selftest accepted a malformed host policy");}
    }
    let expired=selftest_expired_deadline();
    if expired.check().is_ok() || Deadline(None).check().is_err(){
        return Err("render deadline selftest failed");
    }
    // Expire deterministically during ordinary planning, with no media
    // source or directory inputs and no possible artifact publication.
    let script=crate::recipe::parse_stream("mix 48000 1024\nbus Dry master\n",std::path::Path::new(""))
        .map_err(|e|e.reason)?;
    let ticks=std::cell::Cell::new(0usize);
    let check=||{let n=ticks.get()+1;ticks.set(n);if n>=4{expired.check()}else{Ok(())}};
    let limits=crate::preflight::Limits{asset_bytes:0,job_bytes:0,decoded_bytes:0};
    let result=crate::preflight::prepare(&script,&limits,crate::wavetable_source::Bank::empty(),STANDARD,
        &check,|_,_,_|Err("budget planning selftest must not read media"));
    if !matches!(result,Err(e) if e.reason=="stream render reached configured elapsed deadline") ||
       l.live.load(Ordering::Acquire)!=0{
        return Err("expired deterministic planning selftest leaked work or passed");
    }
    Ok(())
}
