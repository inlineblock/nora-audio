// One granular carrier. Caller supplies the opted-in scoped mono source,
// checked proportional Plan and the existing note pitch/held envelope.
// No file opening, no alternate kernel, no bus writes and no hidden switch.
use crate::{audio::SampleSource,granular_phase,granular_plan,held_profile,pitch,resample};
type Position=(i64,i64,i64);
type Stop=&'static str;

pub(crate) struct Admitted{
    pub(crate) edit:granular_plan::Plan,
    pub(crate) input:u32,
    pub(crate) peak:u32,
    pub(crate) filter_setup:usize,
}
impl Admitted{
    pub(crate) fn plan(shape:crate::granular_source::Shape,decl:&crate::granular_source::Declaration,
        input:u32,rate:u32,bend:Option<&pitch::Clock>,envelope:&held_profile::Envelope)->Result<Self,Stop>{
        let peak=bend.map_or(input,|clock|clock.max_rate);
        let step=crate::voice::step(decl.root,shape.rate);
        if (u128::from(step)*u128::from(peak)+u128::from(rate)-1)/u128::from(rate)>=(1u128<<31){
            return Err("granular fundamental crosses mix Nyquist");
        }
        let halo=if input==rate && bend.is_none(){0}else{
            let factor=(peak.max(rate)as usize)*18;
            (factor+rate as usize-1)/rate as usize
        };
        let edit=granular_plan::Plan::new(decl.grains,shape.frames,shape.rate,rate,peak,envelope.note_off(),
            envelope.frames(),halo,1,crate::effects::MAX_BLOCK_FRAMES,shape.phase.seek_ops,
            crate::stream::WORK_UNITS,crate::stream::READ_BYTES,crate::stream::WINDOW_BYTES)?;
        let filter_setup=if let Some(clock)=bend{crate::pitch::work(clock,0,1,rate,1)}
            else{crate::cli::filter_work(peak,1,rate,0,1)};
        Ok(Self{edit,input,peak,filter_setup})
    }
}


#[derive(Clone,Copy)]
pub(crate) struct Clock<'a>{
    pub(crate) input:u32,pub(crate) output:u32,pub(crate) bend:Option<&'a pitch::Clock>,
}

fn relative(now:Position,begin:Position,offset:usize)->Position{
    let (x,r,d)=now;
    let (start,carry,_)=begin;
    let remainder=r-carry;
    (offset as i64+x-start+remainder.div_euclid(d),remainder.rem_euclid(d),d)
}

fn source_phase(root:u32,pos:Position)->u32{
    let (whole,rem,d)=pos;
    let part=(u64::from(root)*rem as u64+d as u64/2)/d as u64;
    root.wrapping_mul(whole as u32).wrapping_add(part as u32)
}

impl<'a> Clock<'a>{
    fn plain(&self,age:usize)->Position{
        let clock=age as i64*i64::from(self.input);
        let den=i64::from(self.output);
        (clock/den,clock%den,den)
    }
    pub(crate) fn at(&self,age:usize)->Position{
        if let Some(bend)=self.bend{bend.phase_provider(age,self.output)(age)}
        else{self.plain(age)}
    }
    fn provider(&self,age:usize)->impl FnMut(usize)->Position+'_{
        let mut dynamic=self.bend.map(|clock|clock.phase_provider(age,self.output));
        move |i| if let Some(clock)=dynamic.as_mut() {clock(i)}else{self.plain(i)}
    }
}

fn rounded(value:i128,d:i128)->i128{
    if value>=0 {(value+d/2)/d}else{(value-d/2)/d}
}

pub(crate) fn render_into(
    plan:&granular_plan::Plan, index:&granular_phase::Index, source:&impl SampleSource,
    clock:Clock<'_>, filter:Option<&resample::Filter>, shape:&held_profile::Envelope,
    first:usize, mix:&mut[i64], sine:&impl Fn(u32)->i64,check:&impl Fn()->Result<(),Stop>
)->Result<(),Stop>{
    if mix.is_empty() || first>=shape.frames() || mix.len()>shape.frames()-first || source.channels()!=1 {
        return Err("granular note output outside admitted mono window");
    }
    let sample_count=source.sample_count();
    let onrate=clock.input==clock.output&&clock.bend.is_none();
    if onrate!=filter.is_none() {return Err("missing shared resampler for granular note clock");}
    let kernel=filter;
    let halo=kernel.map_or(0,|f|f.tap_radius());
    let mut sums=vec![(0i128,0i64);mix.len()];
    let finish=first+mix.len();
    plan.affected(first,mix.len(),|grain|{
        check()?;
        let begin=clock.at(grain.note_offset);
        let phase=source_phase(index.root_step(),begin);
        let chosen=plan.select_center(grain,index.period(),|request|
            index.choose_start(request.source_guess,request.source_lo,request.source_hi,phase,sine))?;
        let low=chosen.note_offset.max(first);
        let end=finish.min(chosen.note_offset+chosen.length);
        let mut at=clock.provider(low);
        // Prove wings once for each intersecting range. Same header-based
        // admitted source layout and existing FIR kernel used for playback.
        let a=relative(clock.at(low),begin,chosen.source_start).0;
        let b=relative(clock.at(end-1),begin,chosen.source_start).0;
        if a<halo as i64 || b<0 || b as usize>=sample_count ||
           halo>=sample_count-(b as usize) {
            return Err("granular source window exceeds prepared footprint");
        }
        for age in low..end {
            if age%4096==0 {check()?;}
            let weight=i64::from(granular_plan::weight(chosen.window_frames,age-chosen.note_offset,sine));
            if weight==0 {continue;}
            let pos=relative(at(age),begin,chosen.source_start);
            let y=if let Some(f)=kernel{f.mono_frame(source,pos)}
                else{source.sample_q20(pos.0 as usize)};
            let total=&mut sums[age-first];
            total.0+=i128::from(y)*i128::from(weight);
            total.1+=weight;
        }
        Ok(())
    })?;
    for (i,((sum,mass),dst)) in sums.into_iter().zip(mix).enumerate(){
        let sample=if mass==0 {0}else{rounded(sum,i128::from(mass))};
        let body=sample*i128::from(shape.at(first+i))/(held_profile::ONE as i128)*3/5;
        *dst=i64::try_from(body).map_err(|_|"granular note source exceeds mixer range")?;
    }
    check()
}
