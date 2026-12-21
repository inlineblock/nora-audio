// Fixed-point one-cycle rolling phase index for a pitched mono grain source.
// This pure layer borrows the same already decoded source range as the grain
// renderer. It does not open files, run a second decoder, or change note pitch.
const TURN:u64=1u64<<32;
const Q15:i64=32767;
const LANDMARKS_PER_CYCLE:usize=24;
// Bound the confidence probe's work; a long recording may have more phase
// rays, but this admission check samples the same distributed evidence.
const RECURRENCE_SAMPLE_POINTS:usize=4096;
const RECURRENCE_LAG_TRIALS:usize=16;
const RECURRENCE_Q:u64=65536;
type Stop=&'static str;
type Contribution=(i64,i64,i64);

#[derive(Clone,Copy)]
struct Ray {x:i16,y:i16}
impl Ray {
    fn valid(&self)->bool {self.x!=0 || self.y!=0}
    fn dot(&self,x:i64,y:i64)->i64 { i64::from(self.x)*x+i64::from(self.y)*y }
    fn cross(&self,x:i64,y:i64)->i64 {i64::from(self.y)*x-i64::from(self.x)*y}
}

#[derive(Clone,Copy)]
pub(crate) struct Layout {
    pub(crate) count:usize,
    pub(crate) period:usize,
    stride:usize,
    rows:usize,
    step:u32,
    pub(crate) index_bytes:usize,
    pub(crate) prepare_ops:usize,
    pub(crate) seek_ops:usize,
}

impl Layout {
    pub(crate) fn estimate(count:usize,step:u64,memory:usize,work:usize)->Result<Self,Stop>{
        if step==0 || step>=TURN/2{return Err("granular recorded root must be below Nyquist");}
        let period=usize::try_from((TURN+step/2)/step).map_err(|_|"invalid granular source period")?;
        if count<period.checked_mul(2).ok_or("granular phase range exceeds platform")? {
            return Err("granular source region must contain two root periods");
        }
        let stride=(period/LANDMARKS_PER_CYCLE).max(1);
        let ticks=(count-1)/stride;
        let rows=ticks+1+usize::from((count-1)%stride!=0);
        let index_bytes=rows.checked_mul(core::mem::size_of::<Ray>())
            .and_then(|n|n.checked_add(core::mem::size_of::<Index>()))
            .ok_or("granular phase memory exceeds platform")?;
        let recurrence_ops=count.min(RECURRENCE_SAMPLE_POINTS)*RECURRENCE_LAG_TRIALS*20;
        let prepare_ops=count.checked_mul(48).and_then(|r|rows.checked_mul(96).and_then(|z|r.checked_add(z)))
            .and_then(|n|n.checked_add(recurrence_ops))
            .ok_or("granular phase work exceeds platform")?;
        let seek_ops=(period/stride+2).checked_mul(48)
            .ok_or("granular phase selection exceeds platform")?;
        if index_bytes>memory || prepare_ops>work {return Err("granular phase index exceeds prepared memory or work admission");}
        Ok(Self{count,period,stride,rows,step:step as u32,index_bytes,prepare_ops,seek_ops})
    }
    fn position(&self,row:usize)->usize {(row*self.stride).min(self.count-1)}
}


pub(crate) struct Index {
    layout:Layout,
    rays:Vec<Ray>,
}

fn integer_root(value:u64)->u64 {
    // Restoring integer square root with fixed worst-case work and no float
    // conventions or external library. Used once per stored landmark.
    let mut bit=1u64<<62;
    let mut rem=value;
    let mut root=0;
    while bit>rem {bit>>=2;}
    while bit!=0 {
        if rem>=root+bit {rem-=root+bit;root=(root>>1)+bit;}
        else {root>>=1;}
        bit>>=2;
    }
    root
}

fn normalized(i:i64,denominator:i64)->i16{
    let n=i*Q15;
    let v=if n>=0 {(n+denominator/2)/denominator} else {-((-n+denominator/2)/denominator)};
    v.clamp(-Q15,Q15) as i16
}

fn rotate(q:i64,r:i64,phase:u32,sine:&impl Fn(u32)->i64)->(i64,i64){
    let s=sine(phase);let c=sine(phase.wrapping_add(1<<30));
    ((q*c-r*s).div_euclid(Q15),(q*s+r*c).div_euclid(Q15))
}

// Validate the declared fundamental implied by the PCM rather than accepting
// noise or arbitrary rich harmonics with locally nonzero projection. A stable
// pitched region repeats at its fundamental period, but not at either flank
// or at a clearly shorter integer subperiod. This is a confidence check, not
// auto-tuning; it neither changes samples nor the user's note clock.
fn recurrence_error(count:usize,span:usize,lag:usize,
    sample:&impl Fn(usize)->i64,check:&impl Fn()->Result<(),Stop>)->Result<u64,Stop>{
    if lag==0 || span==0 || lag>count-span{return Err("granular recurrence exceeds admitted recording");}
    let stride=1+(span-1)/RECURRENCE_SAMPLE_POINTS;
    let mut squared=0u64;
    let mut energy=0u64;
    for (j,i) in (0..span).step_by(stride).enumerate(){
        if j%1024==0{check()?;}
        // Cycle the subsample offsets to avoid locking probes to one phase
        // on a long, exactly periodic file. Last stride clamps within span.
        let pos=i+(j%stride).min(span-i-1);
        let a=(sample(pos)>>20).clamp(-32768,32767);
        let b=(sample(pos+lag)>>20).clamp(-32768,32767);
        let d=a-b;
        squared+=(d*d)as u64;
        energy+=(a*a+b*b)as u64;
    }
    if energy==0{return Ok(u64::MAX);}
    // At most 4096 paired signed PCM16 samples: 2^44 accumulated error
    // times 2^16 fits u64 without relying on saturation.
    Ok((squared*RECURRENCE_Q+energy/2)/energy)
}

fn verify_root(layout:Layout,sample:&impl Fn(usize)->i64,
    check:&impl Fn()->Result<(),Stop>)->Result<(),Stop>{
    let p=layout.period;
    let spread=(p+16)/32;
    let lower=(p*3+2)/4;
    let upper=(p*5+2)/4;
    // All lags use the same relative time support. At least two periods
    // already admitted in Layout::estimate and every actual offset is checked.
    let span=layout.count-upper;
    let score=|lag|recurrence_error(layout.count,span,lag,sample,check);
    let mut fundamental=u64::MAX;
    for d in [p-spread,p-spread/2,p,p+spread/2,p+spread]{
        fundamental=fundamental.min(score(d)?);
    }
    if fundamental==u64::MAX{return Err("granular source range has no reliable pitched phase");}
    // Error 1 means no recurrence; 1/4 means Pearson-like correlation
    // >=.75 under comparable source power at the two measured positions.
    if fundamental>RECURRENCE_Q/4 ||
       score(lower)?.min(score(upper)?)<fundamental+RECURRENCE_Q/32 {
        return Err("granular source does not match declared pitched root");
    }
    for q in [2,3,4]{
        let middle=(p+q/2)/q;
        if middle==0 || middle==p{continue;}
        let s=(middle+16)/32;
        let shorter=score(middle-s)?.min(score(middle)?).min(score(middle+s)?);
        if shorter<fundamental+RECURRENCE_Q/64 {
            return Err("granular source repeats at a shorter period than the declared root");
        }
    }
    Ok(())
}

impl Index {
    pub(crate) fn build(layout:Layout,pcm_q20:&impl Fn(usize)->i64,
        sine:&impl Fn(u32)->i64,check:&impl Fn()->Result<(),Stop>)->Result<Self,Stop> {
        verify_root(layout,pcm_q20,check)?;
        // At most two memory loads per source frame on the shared slice.
        // Use the old sampler's exact signed Q20 lane; do not downsample the
        // source we render. This projection only determines cycle phase.
        let contribution=|i:usize| -> Contribution {
            let x=(pcm_q20(i)>>20).clamp(-32768,32767);
            let phase=layout.step.wrapping_mul(i as u32);
            (x*sine(phase.wrapping_add(1<<30)),-x*sine(phase),x*x)
        };
        let mut rays=Vec::with_capacity(layout.rows);
        let mut num=0usize;
        let mut lo=0usize;let mut hi=0usize;
        let mut sum=(0i64,0i64,0i64);
        for row in 0..layout.rows{
            if row%1024==0 {check()?;}
            let frame=layout.position(row);
            let a=frame.saturating_sub(layout.period/2);
            let b=frame.checked_add(layout.period-layout.period/2).ok_or("granular phase timing exceeds platform")?
                .min(layout.count);
            while lo<a {
                if lo%4096==0{check()?;}
                let v=contribution(lo);
                sum.0-=v.0;sum.1-=v.1;sum.2-=v.2;lo+=1;
            }
            while hi<b {
                if hi%4096==0{check()?;}
                let v=contribution(hi);
                sum.0+=v.0;sum.1+=v.1;sum.2+=v.2;hi+=1;
            }
            let count=(b-a) as i64;
            let phase=layout.step.wrapping_mul(frame as u32);
            let (x,y)=rotate(sum.0.div_euclid(count),sum.1.div_euclid(count),phase,sine);
            let mag=(i128::from(x)*i128::from(x)+i128::from(y)*i128::from(y)) as u64;
            let energy=sum.2.div_euclid(count);
            // Very poor root projection or silence cannot produce a
            // coherent landmark. This is a pitched source capability,
            // not an unvoiced second oscillator chosen as a fallback.
            if mag==0 || energy<64 || i128::from(mag)*10000 < 196*i128::from(energy)*i128::from(Q15)*i128::from(Q15) {
                rays.push(Ray{x:0,y:0});
                continue;
            }
            let scale=integer_root(mag).max(1) as i64;
            rays.push(Ray{x:normalized(x,scale),y:normalized(y,scale)});
            num+=1;
        }
        check()?;
        if num==0{return Err("granular source range has no reliable pitched phase");}
        Ok(Self{layout,rays})
    }

    pub(crate) fn period(&self)->usize { self.layout.period }
    pub(crate) fn root_step(&self)->u32 { self.layout.step }

    fn score(&self,pos:usize,origin:usize,alignment:i64)->Result<(i64,usize,usize),Stop>{
        let distance=pos.abs_diff(origin);
        let sway=usize::try_from((Q15 as u128)*(Q15 as u128)*3*(distance as u128)/
            (200*self.layout.period as u128)).map_err(|_|"granular phase distance exceeds platform")?;
        let merit=alignment-i64::try_from(sway).map_err(|_|"granular phase distance exceeds range")?;
        // Deterministic nearest-then-lower tie rule. The value returned
        // from this helper is ordered with the exact same metric at a knot.
        Ok((merit,usize::MAX-distance,usize::MAX-pos))
    }

    pub(crate) fn choose_start(&self,nominal:usize,lo:usize,hi:usize,note_phase:u32,
        sine:&impl Fn(u32)->i64)->Result<usize,Stop>{
        if lo>nominal || hi<nominal || hi>=self.layout.count ||
           nominal-lo>self.layout.period || hi-nominal>self.layout.period {
            return Err("granular phase seek beyond admitted source range");
        }
        let a=((lo+self.layout.stride-1)/self.layout.stride).min(self.rays.len()-1);
        let b=(hi/self.layout.stride+1).min(self.rays.len());
        let high=if hi==self.layout.count-1 {self.rays.len()}else{b};
        let x=sine(note_phase.wrapping_add(1<<30));let y=sine(note_phase);
        let mut best:Option<((i64,usize,usize),usize)>=None;
        for i in a..high{
            let ray=self.rays[i];
            if !ray.valid(){continue;}
            let pos=self.layout.position(i);
            if pos<lo || pos>hi {continue;}
            let score=self.score(pos,nominal,ray.dot(x,y))?;
            if best.map_or(true,|(old,_)|score>old) {best=Some((score,i));}
        }
        let (mut winner,index)=best.ok_or("no reliable pitched grain center inside source support")?;
        for (i,j) in [(index.saturating_sub(1),index),(index,index+1)] {
            if i==j || j>=self.rays.len(){continue;}
            let a=self.rays[i];let b=self.rays[j];
            if !a.valid() || !b.valid() || a.dot(x,y)<=0 || b.dot(x,y)<=0 {continue;}
            let left=a.cross(x,y);let right=b.cross(x,y);
            if left==right || left*right>0 { continue; }
            let u=self.layout.position(i);let v=self.layout.position(j);
            let part=(v-u)as u128*left.unsigned_abs()as u128/(left-right).unsigned_abs()as u128;
            let tick=u+usize::try_from(part).map_err(|_|"granular local phase interpolation exceeds range")?;
            if lo<=tick && tick<=hi{winner=winner.max(self.score(tick,nominal,Q15*Q15)?);}
        }
        Ok(usize::MAX-winner.2)
    }
}
