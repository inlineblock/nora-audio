// Pitched granular declaration and prepared source. Borrow the same
// same-root WAV descriptor/PCM reader as wavetable, changing neither
// verification nor file formats. The source is decoded once per admitted
// selected region, not on every grain or every note.
use crate::{audio::SampleSource,file_open,granular_phase,granular_plan,master,wavetable_source::OpenedWave};
use std::path::Path;
type Stop=&'static str;


pub(crate) struct Declaration{
    path:String,
    pub(crate) root:u8,
    pub(crate) first:usize,
    pub(crate) end:Option<usize>,
    pub(crate) grains:granular_plan::Spec,
}
impl Declaration {
    pub(crate) fn new(path:&str,root:u8,first:usize,end:Option<usize>,
        grains:granular_plan::Spec)->Result<Self,Stop>{
        if !file_open::wav_name(path) {return Err("granular source needs a scoped .wav basename");}
        if !(12..=96).contains(&root){return Err("granular declared pitched root must be MIDI 12..96");}
        if end.map_or(false,|tail|tail<=first) {return Err("granular source region is empty");}
        if grains.grain_ms==0 || grains.hop_ms==0 || grains.hop_ms>=grains.grain_ms {
            return Err("granular hop must be positive and shorter than its grain");
        }
        Ok(Self{path:path.to_string(),root,first,end,grains})
    }
    pub(crate) fn path(&self)->&str{&self.path}
    pub(crate) fn retained_bytes(&self)->usize{
        core::mem::size_of::<Self>()+self.path.capacity()+4*core::mem::size_of::<usize>()
    }
}

#[derive(Clone,Copy)]
pub(crate) struct Shape{
    pub(crate) first:usize,
    pub(crate) frames:usize,
    pub(crate) rate:u32,
    pub(crate) phase:granular_phase::Layout,
    pub(crate) encoded:usize,
    pub(crate) decoded:usize,
    pub(crate) retained:usize,
    pub(crate) peak_prepare_scratch:usize,
}

pub(crate) struct Entry{source:OpenedWave,pub(crate) shape:Shape}

pub(crate) struct Prepared{
    source:OpenedWave,
    pub(crate) shape:Shape,
    pub(crate) audio:master::SourceAudio,
    pub(crate) phases:granular_phase::Index,
}

impl Entry{
    
    pub(crate) fn open(root:&Path,decl:&Declaration,bytes:&mut usize,
        memory:usize,work:usize,check:&impl Fn()->Result<(),Stop>)->Result<Self,Stop>{
        let source=OpenedWave::open(root,decl.path(),bytes,check)?;
        let span=source.layout();
        if span.channels!=1 {return Err("first granular carrier requires a pitched mono WAV");}
        let end=decl.end.unwrap_or(span.frames());
        if decl.first>=end || end>span.frames(){return Err("granular range is outside the recording");}
        let count=end-decl.first;
        let encoded=count.checked_mul(span.frame_bytes()).ok_or("granular source range exceeds platform")?;
        let decoded=master::decoded_bytes(encoded,&span.format);
        if encoded>*bytes||decoded>memory{return Err("granular source range exceeds remaining input or sample memory");}
        let phase=granular_phase::Layout::estimate(count,crate::voice::step(decl.root,span.rate),
            memory-decoded,work)?;
        let retained=decoded.checked_add(phase.index_bytes).ok_or("granular resident source exceeds platform")?;
        // Decode owns encoded staging temporarily. Phase preparation
        // borrows the eventual immutable PCM and allocates only its index.
        // Charge a conservative combined peak across both stages.
        if retained>memory || encoded>memory-retained{return Err("granular sample preparation exceeds memory budget");}
        *bytes-=encoded;
        let shape=Shape{first:decl.first,frames:count,rate:span.rate,phase,encoded,decoded,
            retained,peak_prepare_scratch:encoded};
        Ok(Self{source,shape})
    }

    
    pub(crate) fn prepare(mut self,check:&impl Fn()->Result<(),Stop>)->Result<Prepared,Stop>{
        check()?;
        self.source.current()?;
        let mut reserve=self.shape.encoded;
        let audio=self.source.range(self.shape.first,self.shape.frames,&mut reserve,self.shape.decoded)?;
        if reserve!=0{return Err("granular source read does not match admission");}
        self.source.current()?;
        let index=granular_phase::Index::build(self.shape.phase,&|i|audio.sample_q20(i),
            &crate::voice::sine,check)?;
        self.source.current()?;
        Ok(Prepared{source:self.source,shape:self.shape,audio,phases:index})
    }
}

impl Prepared{
    
    pub(crate) fn check_source(&self)->Result<(),Stop>{self.source.current()}
}
