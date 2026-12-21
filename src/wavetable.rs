// Private source-only core. A same-root resolver owns source decoding.
// This module takes complete phase-aligned mono cycles; no opens or clocks.
const TURN:u64=1u64<<32;
const PCM_PEAK:i64=32768i64<<20;
pub(crate) const MORPH_ONE:u32=1<<20;
type Complex=(i64,i64);
type Stop=&'static str;

#[derive(Clone, Copy)]
pub(crate) struct Shape {
    pub(crate) cycle:usize,pub(crate) frames:usize,pub(crate) levels:usize,
    pub(crate) retained:usize,pub(crate) scratch:usize,pub(crate) work:usize,
}
impl Shape {
    pub(crate) fn estimate(samples:usize,cycle:usize,memory:usize,work:usize)->Result<Self,Stop> {
        // Radix geometry is an authoring shape, not a musical duration cap.
        if cycle<4 || !cycle.is_power_of_two() || samples==0 || samples%cycle!=0 {
            return Err("wavetable needs complete power-of-two cycles of at least four samples");
        }
        let log=cycle.trailing_zeros() as usize;
        let levels=if cycle==4{1}else{log};let frames=samples/cycle;
        let retained=samples.checked_mul(levels).and_then(|n|n.checked_mul(8))
            .and_then(|n|n.checked_add(levels*core::mem::size_of::<Level>()+core::mem::size_of::<Prepared>()))
            .ok_or("wavetable retained size exceeds integer range")?;
        let scratch=cycle.checked_mul(48).ok_or("wavetable prep scratch exceeds integer range")?;
        let estimate=samples.checked_mul((levels+1)*log*10+levels*4).ok_or("wavetable prep work exceeds integer range")?;
        if retained>memory || scratch>memory-retained || estimate>work {
            return Err("wavetable exceeds retained-memory or preparation-work budget");
        }
        Ok(Self{cycle,frames,levels,retained,scratch,work:estimate})
    }
}

struct Level {harmonics:usize,periodic:Vec<i64>}

pub(crate) struct Prepared {shape:Shape,levels:Vec<Level>}
#[derive(Clone, Copy)]
pub(crate) struct Band(usize);
fn div_round(v:i128,d:i128)->i64 {
    if v<0 {-(((-v+d/2)/d) as i64)} else {((v+d/2)/d) as i64}
}
fn fft(x:&mut [Complex],tw:&[Complex],inv:bool,check:&impl Fn()->Result<(),Stop>)->Result<(),Stop> {
    let n=x.len();let bits=n.trailing_zeros();
    for j in 1..n {
        if j%4096==0 {check()?;}
        let to=j.reverse_bits()>>(usize::BITS-bits);
        if to>j{x.swap(j,to);}
    }
    let mut span=2;
    while span<=n {
        check()?;let m=span/2;let stride=n/span;let mut visited=0;
        for a in (0..n).step_by(span) {
            for k in 0..m {
                if visited%4096==0 {check()?;} visited+=1;
                let (c,neg_s)=tw[k*stride];
                let s=if inv{-neg_s}else{neg_s};
                let (u,v)=x[a+k+m];
                let u1=div_round(u as i128*c as i128-v as i128*s as i128,32767);
                let v1=div_round(u as i128*s as i128+v as i128*c as i128,32767);
                let (u0,v0)=x[a+k];
                let plus=(u0+u1,v0+v1);let minus=(u0-u1,v0-v1);
                if inv {x[a+k]=plus;x[a+k+m]=minus;}
                else {
                    // Normalize the forward transform by 1/N.
                    x[a+k]=(div_round(plus.0 as i128,2),div_round(plus.1 as i128,2));
                    x[a+k+m]=(div_round(minus.0 as i128,2),div_round(minus.1 as i128,2));
                }
            }
        }
        if span==n{break;}
        span*=2;
    }
    Ok(())
}
impl Prepared {
    pub(crate) fn new_through(shape:Shape,
        mut read_row:impl FnMut(usize,&mut [i64])->Result<(),Stop>,
        sine:&impl Fn(u32)->i64,check:&impl Fn()->Result<(),Stop>)->Result<Self,Stop> {
        let n=shape.cycle;
        let mut levels=(0..shape.levels).map(|j|{
            let harmonics=if j+1==shape.levels{n/2-1}else{1usize<<j};
            Level{harmonics,periodic:Vec::with_capacity(n * shape.frames)}
        }).collect::<Vec<_>>();
        let mut tw=Vec::with_capacity(n/2);
        for k in 0..n/2 {
            if k%4096==0{check()?;}
            let a=((k as u64)*(TURN/n as u64)) as u32;
            tw.push((sine(a.wrapping_add(1<<30)),-sine(a)));
        }
        let mut fft0=vec![(0,0);n];let mut tmp=vec![(0,0);n];
        let mut peak=0u64;
        let mut row=vec![0i64;n];
        for number in 0..shape.frames{
            check()?;
            read_row(number*n,&mut row)?;
            for (i,(dst,&v)) in fft0.iter_mut().zip(&row).enumerate() {
                if i%4096==0{check()?;}
                if v< -PCM_PEAK || v>=PCM_PEAK {return Err("wavetable contains PCM outside its expected normalized range");}
                *dst=(v,0);
            }
            fft(&mut fft0,&tw,false,check)?;
            for level in &mut levels {
                tmp.copy_from_slice(&fft0);
                tmp[0]=(0,0);
                tmp[level.harmonics+1..n-level.harmonics].fill((0,0));
                fft(&mut tmp,&tw,true,check)?;
                for (i,&(real,_)) in tmp.iter().enumerate(){
                    if i%4096==0{check()?;}
                    peak=peak.max(real.unsigned_abs());
                    level.periodic.push(real);
                }
            }
        }
        // Preserve inter-frame balance if reconstruction overshoots the
        // source scale. Enforce the range for both linear interpolation products.
        if peak>=PCM_PEAK as u64 {
            for level in &mut levels {
                for part in level.periodic.chunks_mut(4096) {
                    check()?;
                    for v in part {
                        *v=div_round(*v as i128*(PCM_PEAK-1) as i128,peak as i128);
                    }
                }
            }
        }
        Ok(Self{shape,levels})
    }
    pub(crate) fn retained_bytes(&self)->usize {self.shape.retained}
    pub(crate) fn choose_band(&self,max_step:u64)->Result<Band,Stop> {
        if max_step==0 || max_step>=TURN/2{return Err("wavetable fundamental must be below Nyquist");}
        let last=((TURN/2-1)/max_step) as usize;
        let ix=self.levels.partition_point(|j|j.harmonics<=last);
        if ix==0{return Err("wavetable has no audible band");}
        Ok(Band(ix-1))
    }
    pub(crate) fn sample(&self,band:Band,phase:u32,morph:u32)->i64 {
        let values=&self.levels[band.0].periodic;
        let n=self.shape.cycle;
        let p=phase as u64*n as u64;
        let i=(p>>32) as usize;let j=(i+1)&(n-1);let frac=((p>>16)&65535) as i64;
        let frame=morph.min(MORPH_ONE) as u64*(self.shape.frames-1) as u64;
        let a=(frame/MORPH_ONE as u64) as usize;
        let b=(a+1).min(self.shape.frames-1);let mix=(frame%MORPH_ONE as u64) as i64;
        let scoped=|w:usize|{
            let s=values[w*n+i];let e=values[w*n+j];
            s+(e-s)*frac/65536
        };
        let from=scoped(a);let to=scoped(b);
        from+(to-from)*mix/MORPH_ONE as i64
    }
}
