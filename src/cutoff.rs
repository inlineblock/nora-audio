// A moving lowpass on the existing effect chain. The same stationary
// coefficients are realized in a contractive normalized lattice so
// a changing cutoff does not interpolate an unbounded direct-form state.
use crate::effects::{self, fadd, fdiv, fmul, fsub, GainPoint};

const GRID: usize=128;
const RANGE: &str="lowpass cutoff curve values must be 0..1000";
const DENORMAL:f64=1e-25;

#[derive(Clone)]
pub(crate) struct Settings {
    pub low: f64,
    pub high: f64,
    pub q: f64,
    pub points: Vec<GainPoint>,
}

impl Settings {
    fn fixed_position(&self) -> Option<u32> {
        let v=self.points.first()?.gain_milli;
        if self.low==self.high || self.points.iter().all(|p|p.gain_milli==v) {Some(v)} else {None}
    }

    pub(crate) fn validate(&self, rate:u32)->Result<(), &'static str> {
        if self.high<self.low {return Err("lowpass cutoff endpoints must be ordered");}
        let _=effects::low_pass_biquad(rate,self.low,self.q)?;
        let _=effects::low_pass_biquad(rate,self.high,self.q)?;
        if self.points.is_empty() || self.points.len()>effects::MAX_GAIN_POINTS ||
            self.points.iter().any(|p|p.gain_milli>1000) {
            return Err(RANGE);
        }
        Ok(())
    }

    pub(crate) fn budget(&self,rate:u32,frames:usize)->Result<(usize,usize), &'static str> {
        self.validate(rate)?;
        if self.points.last().map_or(false,|k|k.frame>=frames) {
            return Err("lowpass cutoff curve point lies outside mix");
        }
        if self.fixed_position().is_some() {return Ok((192,0));}
        // Table and its exact bounded interpolation cursor, not PCM storage.
        let state=512+(GRID+1)*core::mem::size_of::<Row>()+self.points.len()*32;
        let work=frames.checked_mul(22).and_then(|v|v.checked_add((GRID+1)*6+self.points.len()))
            .ok_or("lowpass cutoff work exceeds render budget")?;
        Ok((state,work))
    }

    fn frequency(&self,control:f64)->f64 {
        if control<=0.0 {self.low}
        else if control>=1.0 {self.high}
        else {fmul(self.low,fmul(fdiv(self.high,self.low).ln(),control).exp())}
    }
}

#[derive(Clone, Copy)]
struct Row {
    k1:f64, s1:f64, k2:f64, s2:f64, c1:f64, c2:f64, b0:f64,
}

impl Row {
    fn new(rate:u32,hz:f64,q:f64)->Result<Self,&'static str> {
        let (num,den)=effects::low_pass_biquad(rate,hz,q)?.coefficients();
        let [b0,b1,b2]=num;
        let [a1,a2]=den;
        let k2=a2;
        let k1=fdiv(a1,fadd(1.0,k2));
        if k1.abs()>=1.0 || k2.abs()>=1.0 {return Err("lowpass cutoff has no lattice decay margin");}
        let s1=fmul(fsub(1.0,k1),fadd(1.0,k1)).sqrt();
        let s2=fmul(fsub(1.0,k2),fadd(1.0,k2)).sqrt();
        let h1=fsub(b1,fmul(a1,b0));
        let h2=fsub(fsub(b2,fmul(a1,h1)),fmul(a2,b0));
        let along=fdiv(h1,s2);
        let across=fdiv(fadd(h2,fmul(fmul(k1,k2),h1)),fmul(s1,s2));
        let c1=fsub(fmul(along,s1),fmul(across,k1));
        let c2=fadd(fmul(along,k1),fmul(across,s1));
        if !c1.is_finite() || !c2.is_finite() {return Err("invalid lowpass lattice coefficient");}
        Ok(Self {k1,s1,k2,s2,c1,c2,b0})
    }

    #[inline]
    fn at(self,other:Self,t:f64)->Self {
        let lerp=|a,b|fadd(a,fmul(fsub(b,a),t));
        Self {k1:lerp(self.k1,other.k1),s1:lerp(self.s1,other.s1),k2:lerp(self.k2,other.k2),
            s2:lerp(self.s2,other.s2),c1:lerp(self.c1,other.c1),c2:lerp(self.c2,other.c2),
            b0:lerp(self.b0,other.b0)}
    }

    #[inline]
    fn process(self, x:f64, state:&mut(f64,f64))->f64 {
        let (u,v)=*state;
        let output=fadd(fadd(fmul(self.c1,u),fmul(self.c2,v)),fmul(self.b0,x));
        // With zero input, the matrices have orthogonal columns, the
        // second attenuated by k2. Interpolation of normalized rotation
        // pairs stays inside the unit disk. Preserve these states on every
        // frame, through plateaus and returns; never refresh a filter state.
        let f=fsub(fmul(self.s2,x),fmul(self.k2,v));
        let next_u=fsub(fmul(self.s1,f),fmul(self.k1,u));
        let next_v=fadd(fmul(self.k1,f),fmul(self.s1,u));
        *state=(if next_u.abs()<DENORMAL {0.0} else {next_u},if next_v.abs()<DENORMAL {0.0} else {next_v});
        output
    }
}


struct Motion {
    table:Vec<Row>,
    active:Row,
    curve:effects::Automation,
    frame:usize,
    last:f64,
    memories:[(f64,f64);2],
}

impl Motion {
    fn process(&mut self, input:(f64,f64))->(f64,f64) {
        let t=self.curve.gain(self.frame).clamp(0.0,1.0);
        self.frame+=1;
        // A common long plateau reuses the same coefficients; no designs
        // or transcendentals in the sample loop in either case.
        if t!=self.last {
            let scaled=fmul(t,GRID as f64);
            let integral=scaled.floor();
            let i:usize=integral as usize;
            self.active=if i==GRID {self.table[GRID]}
                else {self.table[i].at(self.table[i+1],fsub(scaled,integral))};
            self.last=t;
        }
        let left=self.active.process(input.0,&mut self.memories[0]);
        let right=self.active.process(input.1,&mut self.memories[1]);
        (left,right)
    }
}


pub(crate) struct Processor {
    fixed:Option<effects::Biquad>,
    moving:Option<Box<Motion>>,
}

impl Processor {
    pub(crate) fn new(rate:u32,s:&Settings)->Result<Self,&'static str> {
        s.validate(rate)?;
        if let Some(milli)=s.fixed_position() {
            let frequency=s.frequency(fmul(milli as f64,0.001));
            return Ok(Self {fixed:Some(effects::low_pass_biquad(rate,frequency,s.q)?),moving:None});
        }
        let curve=effects::scalar_automation(&s.points,1000,RANGE)?;
        let mut table=Vec::with_capacity(GRID+1);
        for i in 0..=GRID {
            table.push(Row::new(rate,s.frequency(fdiv(i as u32 as f64,GRID as u32 as f64)),s.q)?);
        }
        let active=table[0];
        Ok(Self {fixed:None,moving:Some(Box::new(Motion {table,active,curve,frame:0,last:-1.0,
            memories:[(0.0,0.0);2]}))})
    }

    pub(crate) fn process(&mut self,input:(f64,f64))->Result<(f64,f64), &'static str> {
        if let Some(f)=&mut self.fixed {return Ok((f.capture(0,input.0),f.capture(1,input.1)));}
        Ok(self.moving.as_mut().ok_or("missing lowpass cutoff state")?.process(input))
    }
}
