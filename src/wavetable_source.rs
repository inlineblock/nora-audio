// Nora scoped data-driven sample carrier. Source acquisition is separate from
// both pure instrument parsing and the held phase/gate. Draft, not compiled.
use crate::{audio::SampleSource, file_open, mcp, stream, wave, wavetable};
use std::path::Path;

const ONE_MILLI:u16=1000;


pub(crate) struct Declaration {
    path:String,
    cycle:usize,
    from:u16,
    to:u16,
}

impl Declaration {
    pub(crate) fn new(path:&str,cycle:usize,morph:&str)->Result<Self,&'static str> {
        if !file_open::wav_name(path) {return Err("wavetable needs a scoped .wav basename");}
        if cycle<4 || !cycle.is_power_of_two(){return Err("wavetable cycle must be a power of two of at least four samples");}
        let (a,b)=morph.split_once(':').ok_or("wavetable morph must be START:END in 0..1000")?;
        let number=|s:&str|s.parse::<u16>().ok().filter(|v|*v<=ONE_MILLI).ok_or("wavetable morph coordinates must be in 0..1000");
        Ok(Self{path:path.to_string(),cycle,from:number(a)?,to:number(b)?})
    }
    pub(crate) fn path(&self)->&str {self.path.as_str()}
    pub(crate) fn cycle(&self)->usize {self.cycle}
    pub(crate) fn endpoints(&self)->(u16,u16) {(self.from,self.to)}
    pub(crate) fn retained_bytes(&self)->usize {
        core::mem::size_of::<Self>()+self.path.capacity()+4*core::mem::size_of::<usize>()
    }

    pub(crate) fn coordinate(&self,age:usize,authored_span:usize,note_off:usize)->u32 {
        // Preserve the note's actual authored time — no accelerating the
        // sweep to reach END on a short export or an early close.
        let full=wavetable::MORPH_ONE as u64;
        let t=age.min(note_off).min(authored_span) as u64*full/(authored_span.max(1) as u64);
        let mix=self.from as u64*(full-t)+self.to as u64*t;
        ((mix+(ONE_MILLI as u64)/2)/ONE_MILLI as u64) as u32
    }
}

// Both held recording carriers obtain and verify the same local
// descriptor and typed PCM reads. Metadata can admit a region without
// decoding; the prepared carrier owns the same opened-file identity.

pub(crate) struct OpenedWave {
    file:std::fs::File,
    layout:wave::Layout,
    version:(u64,i64,i64),
}
impl OpenedWave {
    
    pub(crate) fn open(root:&Path,path:&str,input:&mut usize,
        check:&impl Fn()->Result<(),&'static str>)->Result<Self,&'static str>{
        check()?;
        let (mut file,length)=mcp::open_source(root,path)?;
        let version=stream::version(&file)?;
        let layout=mcp::read_layout(&mut file,length,input)?;
        let opened=Self{file,layout,version};
        opened.current()?;
        Ok(opened)
    }
    pub(crate) fn layout(&self)->&wave::Layout {&self.layout}
    
    pub(crate) fn current(&self)->Result<(),&'static str>{
        if self.version!=stream::version(&self.file)? {return Err("held recording source changed during processing");}
        Ok(())
    }
    
    pub(crate) fn range(&mut self,first:usize,count:usize,input:&mut usize,
        memory:usize)->Result<crate::master::SourceAudio,&'static str>{
        mcp::read_clip(&mut self.file,&self.layout,first,count,input,memory,false)
    }
}


pub(crate) struct Entry {
    file:std::fs::File,
    layout:wave::Layout,
    version:(u64,i64,i64),
    info:wavetable::Shape,
    row_decoded:usize,
    row_encoded:usize,
}
impl Entry {
    
    pub(crate) fn open(root:&Path,spec:&Declaration,input:&mut usize,
        memory:usize,work:usize,check:&impl Fn()->Result<(),&'static str>)->Result<Self,&'static str> {
        // Same bounded regular-file/no-follow guarded open as mix layers.
        let opened=OpenedWave::open(root,spec.path(),input,check)
            .map_err(|error|if error=="held recording source changed during processing"
                  {"wavetable source changed while reading header"}else{error})?;
        let layout=opened.layout();
        if layout.channels!=1 {return Err("wavetable WAV must be mono");}
        if layout.sample_bytes>*input {return Err("wavetable exceeds remaining input budget");}
        let row_encoded=spec.cycle.checked_mul(layout.frame_bytes()).ok_or("wavetable row exceeds integer range")?;
        let row_decoded=crate::master::decoded_bytes(row_encoded,&layout.format);
        let staging=row_encoded.checked_add(row_decoded).ok_or("wavetable row allocation exceeds integer range")?;
        // Header-only estimate but reserve future physical data I/O once.
        if staging>memory{return Err("wavetable decoded staging exceeds remaining memory");}
        let info=wavetable::Shape::estimate(layout.frames(),spec.cycle,memory-staging,work)?;
        *input-=layout.sample_bytes;
        opened.current().map_err(|error|if error=="held recording source changed during processing"
            {"wavetable source changed while reading header"}else{error})?;
        let OpenedWave{file,layout,version}=opened;
        Ok(Self{file,layout,version,info,row_decoded,row_encoded})
    }

    pub(crate) fn estimate(&self)->(usize,usize,usize) {
        let shape=self.info;
        (shape.retained,shape.scratch+self.row_decoded+self.row_encoded,shape.work)
    }

    
    pub(crate) fn prepare(mut self,sine:&impl Fn(u32)->i64,
        check:&impl Fn()->Result<(),&'static str>)->Result<Table,&'static str> {
        check()?;
        if self.version!=stream::version(&self.file)? {return Err("wavetable source changed before rendering");}
        let mut reserved=self.layout.sample_bytes;
        let table=wavetable::Prepared::new_through(self.info,|first,row|{
            check()?;
            // Only one cycle's decoded SourceAudio. No full decoded table
            // and no closure that reopens the same name for every note.
            let pcm=mcp::read_clip(&mut self.file,&self.layout,first,row.len(),
                &mut reserved,self.row_decoded,false)?;
            for (i,v) in row.iter_mut().enumerate(){
                if i%4096==0 {check()?;}
                *v=pcm.sample_q20(i);
            }
            Ok(())
        },sine,check)?;
        if reserved!=0 || self.version!=stream::version(&self.file)? {return Err("wavetable source changed during preparation");}
        Ok(Table{data:table,file:self.file,version:self.version})
    }
}

// Both held file voices use this one per-root typed prepared bank.
// Shape keys do not include any note clock, envelope, scan or morph.
#[derive(Clone,Copy,PartialEq,Eq,PartialOrd,Ord)]
enum ShapeKey {
    Wavetable(usize),
    Granular { first:usize, end:Option<usize>, root:u8 },
}

#[derive(Clone,Copy)]
pub(crate) enum Request<'a>{
    Wavetable(&'a Declaration),
    Granular(&'a crate::granular_source::Declaration),
}
impl<'a> Request<'a> {
    pub(crate) fn path(&self)->&'a str{
        match self{
            Self::Wavetable(s)=>s.path(),
            Self::Granular(s)=>s.path(),
        }
    }
    fn key(&self)->ShapeKey {
        match self {
            Self::Wavetable(s)=>ShapeKey::Wavetable(s.cycle),
            Self::Granular(s)=>ShapeKey::Granular{first:s.first,end:s.end,root:s.root},
        }
    }
    fn label(&self)->&'static str {
        match self {Self::Wavetable(_)=>"wavetable",Self::Granular(_)=>"granular"}
    }
}

type Keys=std::collections::BTreeMap<String,std::collections::BTreeMap<ShapeKey,usize>>;
fn lookup(keys:&Keys,spec:Request<'_>)->Option<usize>{
    keys.get(spec.path()).and_then(|r|r.get(&spec.key())).copied()
}

#[derive(Clone,Copy)]
pub(crate) struct Cost {
    pub(crate) files:usize,
    pub(crate) input:usize,
    pub(crate) resident:usize,
    pub(crate) work:usize,
}

enum Pending {
    Wavetable(Entry),
    Granular(crate::granular_source::Entry),
}

enum PreparedEntry {
    Wavetable(Table),
    Granular(crate::granular_source::Prepared),
}
impl Pending {
    
    fn open(root:&Path,spec:Request<'_>,left:&mut usize,memory:usize,work:usize,
        check:&impl Fn()->Result<(),&'static str>)->Result<Self,&'static str>{
        match spec {
            Request::Wavetable(s)=>Ok(Self::Wavetable(Entry::open(root,s,left,memory,work,check)?)),
            Request::Granular(s)=>Ok(Self::Granular(crate::granular_source::Entry::open(root,s,left,memory,work,check)?)),
        }
    }
    fn estimate(&self)->(usize,usize,usize) {
        match self {
            Self::Wavetable(w)=>w.estimate(),
            Self::Granular(g)=>(g.shape.retained,g.shape.peak_prepare_scratch,g.shape.phase.prepare_ops),
        }
    }
    
    fn prepare(self,check:&impl Fn()->Result<(),&'static str>)->Result<PreparedEntry,&'static str>{
        match self{
            Self::Wavetable(w)=>Ok(PreparedEntry::Wavetable(w.prepare(&crate::voice::sine,check)?)),
            Self::Granular(g)=>Ok(PreparedEntry::Granular(g.prepare(check)?)),
        }
    }
}


pub(crate) struct Bank {
    keys:Keys,
    entries:Vec<Pending>,
    pub(crate) cost:Cost,
    peak_row:usize,
    retained:usize,
}


pub(crate) struct Table {
    data:wavetable::Prepared,
    file:std::fs::File,
    version:(u64,i64,i64),
}


pub(crate) struct Prepared {
    keys:Keys,
    tables:Vec<PreparedEntry>,
    retained:usize,
}

impl Bank {
    pub(crate) fn empty()->Self{
        Self{keys:std::collections::BTreeMap::new(),entries:Vec::new(),
             cost:Cost{files:0,input:0,resident:0,work:0},peak_row:0,retained:0}
    }

    
    pub(crate) fn collect(script:&crate::recipe::Recipe,root:&Path,
          per_file:usize,input:usize,memory:usize,work:usize,prior:Option<&Prepared>,
          check:&impl Fn()->Result<(),&'static str>)->Result<Self,crate::recipe::Diagnostic> {
        let mut bank=Self::empty();
        for (index,layer) in script.layers.iter().enumerate() {
            if index%64==0{check().map_err(|reason|crate::recipe::Diagnostic::layer(layer.line,reason))?;}
            let Some(spec)=layer.note.as_ref().and_then(|note|note.synth.as_ref()).and_then(|voice|voice.prepared_source()) else {continue;};
            if lookup(&bank.keys,spec).is_some() || prior.map_or(false,|p|lookup(&p.keys,spec).is_some()){continue;}
            let field=spec.label();
            if bank.entries.len()+prior.map_or(0,|p|p.tables.len())>=crate::preflight::SOURCE_SLOTS {
                return Err(crate::recipe::Diagnostic::new(layer.line,field,"source table exceeds planning metadata budget"));
            }
            let limit=per_file.min(input-bank.cost.input);
            let mut remaining=limit;
            let entry=Pending::open(root,spec,&mut remaining,memory-bank.retained,work-bank.cost.work,check)
                .map_err(|e|crate::recipe::Diagnostic::new(layer.line,field,e))?;
            let (held,row,ops)=entry.estimate();
            // Sparse phase index and decoded granular source remain resident;
            // a wavetable retains its mip levels. Peak staging is one whole
            // admitted operation, never duplicated by notes or aliases.
            let largest=bank.peak_row.max(row);
            if held>memory-bank.retained || largest>memory-bank.retained-held {
                let reason=match spec {
                    Request::Wavetable(_)=>"wavetable set exceeds decoded memory budget",
                    Request::Granular(_)=>"granular set exceeds decoded memory budget",
                };
                return Err(crate::recipe::Diagnostic::new(layer.line,field,reason));
            }
            let id=bank.entries.len();
            bank.keys.entry(spec.path().to_string()).or_insert_with(std::collections::BTreeMap::new)
                .insert(spec.key(),id);
            bank.entries.push(entry);
            bank.retained+=held;
            bank.peak_row=largest;
            bank.cost=Cost{files:id+1,input:bank.cost.input+limit-remaining,resident:bank.retained+largest,
                           work:bank.cost.work+ops};
        }
        Ok(bank)
    }

    pub(crate) fn grain_shape(&self,spec:&crate::granular_source::Declaration, prior:Option<&Prepared>)
        ->Result<crate::granular_source::Shape,&'static str>{
        if let Some(pick)=lookup(&self.keys,Request::Granular(spec)) {
            return match self.entries.get(pick) {
                Some(Pending::Granular(g))=>Ok(g.shape),
                _=>Err("source bank entry is not granular"),
            };
        }
        Ok(prior.ok_or("missing admitted granular source shape")?.granular(spec)?.shape)
    }

    
    pub(crate) fn prepare(self,check:&impl Fn()->Result<(),&'static str>)->Result<Prepared,&'static str> {
        let keys=self.keys;
        let mut tables=Vec::with_capacity(self.entries.len());
        for entry in self.entries{
            check()?;
            tables.push(entry.prepare(check)?);
        }
        Ok(Prepared{keys,tables,retained:self.retained})
    }
}

impl Prepared {
    pub(crate) fn empty()->Self {
        Self{keys:std::collections::BTreeMap::new(),tables:Vec::new(),retained:0}
    }
    pub(crate) fn retained_bytes(&self)->usize {self.retained}

    pub(crate) fn extend(&mut self,other:Self)->Result<(),&'static str>{
        let start=self.tables.len();
        for (name,cycles) in other.keys {
            let entries=self.keys.entry(name).or_insert_with(std::collections::BTreeMap::new);
            for (shape,slot) in cycles {
                if entries.insert(shape,start+slot).is_some(){return Err("duplicate prepared held source");}
            }
        }
        self.tables.extend(other.tables);
        self.retained+=other.retained;
        Ok(())
    }

    pub(crate) fn get(&self,decl:Option<&Declaration>)->Result<Option<&wavetable::Prepared>,&'static str> {
        let Some(spec)=decl else {return Ok(None);};
        let index=lookup(&self.keys,Request::Wavetable(spec)).ok_or("missing prepared wavetable reference")?;
        match self.tables.get(index){
            Some(PreparedEntry::Wavetable(w))=>Ok(Some(&w.data)),
            _=>Err("missing prepared wavetable"),
        }
    }
    pub(crate) fn granular(&self,spec:&crate::granular_source::Declaration)
        ->Result<&crate::granular_source::Prepared,&'static str>{
        let index=lookup(&self.keys,Request::Granular(spec)).ok_or("missing prepared granular reference")?;
        match self.tables.get(index){
            Some(PreparedEntry::Granular(g))=>Ok(g),
            _=>Err("missing prepared granular recording"),
        }
    }

    
    pub(crate) fn check_sources(&self)->Result<(),&'static str> {
        for table in &self.tables{
            match table{
                PreparedEntry::Granular(t)=>t.check_source()?,
                PreparedEntry::Wavetable(t)=>{
                    if t.version!=stream::version(&t.file)? {return Err("wavetable source changed during render");}
                }
            }
        }
        Ok(())
    }
}
