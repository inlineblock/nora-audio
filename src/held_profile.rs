// Immutable authored additive profiles and one absolute-age held envelope.
// These types are borrowed by strikes; nothing here allocates per output frame.
pub(crate) const ONE: u64 = 1 << 20;
// Lowest selectable key is MIDI 12. Bends can lower it by an octave, so
// a sparse harmonic >=6000 is above 48k even at the lowest available pitch.
const IRRELEVANT_HARMONIC: u16 = 6000;

#[derive(Clone, Copy)]
pub(crate) struct Partial {
    pub index: u16,
    pub weight: i16,
}


pub(crate) struct Profile {
    partials: Vec<Partial>,
    absolute_weight: u32,
}

impl Profile {
    pub(crate) fn read(spec: &str) -> Result<Self, &'static str> {
        let mut partials = Vec::<Partial>::new();
        let mut absolute_weight = 0u32;
        for pair in spec.split(',') {
            let (key, value) = pair.split_once(':').ok_or("partials needs HARMONIC:WEIGHT pairs")?;
            let index = key.parse::<u16>().ok().filter(|n| *n > 0 && *n < IRRELEVANT_HARMONIC)
                .ok_or("partial harmonic must fit a supported pitch/sample-rate pair")?;
            let weight = value.parse::<i16>().ok().filter(|n| *n != 0 && (-1000..=1000).contains(n))
                .ok_or("partial weight must be -1000..1000 and not zero")?;
            if partials.last().map_or(false, |tail| tail.index >= index) {
                return Err("partial harmonics must be unique and increasing");
            }
            absolute_weight += weight.unsigned_abs() as u32;
            partials.push(Partial { index, weight });
        }
        Ok(Self { partials, absolute_weight })
    }

    pub(crate) fn active(&self, peak_base_step: u64) -> Result<&[Partial], &'static str> {
        if peak_base_step == 0 || peak_base_step >= (1u64 << 31) {
            return Err("held voice fundamental must be below Nyquist");
        }
        // Use the sweep peak once, not per frame. Partial level never pops.
        let count = self.partials.partition_point(|p| peak_base_step * (p.index as u64) < (1u64 << 31));
        if count == 0 { return Err("no audible harmonics at this note and mix rate"); }
        Ok(&self.partials[..count])
    }

    pub(crate) fn count(&self) -> usize { self.partials.len() }

    pub(crate) fn normalization(&self) -> u32 {
        // Keep set gain independent of whether some partials are inaudible.
        self.absolute_weight
    }

    pub(crate) fn bytes(&self) -> usize {
        core::mem::size_of::<Partial>() * self.partials.capacity() + core::mem::size_of::<Self>()
    }
}

#[derive(Clone, Copy)]
pub(crate) struct Envelope {
    attack: usize,
    decay: usize,
    sustain: u64,
    gate: usize,
    release: usize,
    release_from: u64,
    frames: usize,
}

fn milli(rate: u32, ms: u32) -> Result<usize, &'static str> {
    usize::try_from((u64::from(rate) * u64::from(ms) + 500) / 1000)
        .map_err(|_| "held voice envelope is outside the frame range")
}

fn smooth(age: usize, span: usize) -> u64 {
    if age >= span || span == 0 { return ONE; }
    let t = age as u64 * ONE / span as u64;
    t * t * (3 * ONE - 2 * t) / (ONE * ONE)
}

impl Envelope {
    pub(crate) fn prepare(rate: u32, attack_ms: u32, decay_ms: u32, sustain_milli: u32,
                          release_ms: u32, note_off: usize, available: usize) -> Result<Self, &'static str> {
        if !(8000..=96000).contains(&rate) { return Err("invalid held voice rate"); }
        // No arbitrary musical duration ceiling. Only the actual clipped
        // number of generated frames contributes to the shared work budget.
        if attack_ms == 0 || decay_ms == 0 || sustain_milli > 1000 || release_ms == 0 || note_off == 0 {
            return Err("invalid held voice envelope");
        }
        let attack = milli(rate, attack_ms)?;
        let decay = milli(rate, decay_ms)?;
        let sustain = (u64::from(sustain_milli) * ONE + 500) / 1000;
        let release = milli(rate, release_ms)?;
        // Output truncation does not pull note-off or change the release
        // speed. Arbitrary windows compute the same untruncated prefix.
        let frames = if note_off >= available { available }
            else { note_off + release.min(available - note_off) };
        let mut this = Self { attack, decay, sustain, gate: note_off, release, release_from: 0, frames };
        this.release_from = this.body(note_off);
        Ok(this)
    }

    pub(crate) fn frames(&self) -> usize { self.frames }
    pub(crate) fn note_off(&self) -> usize { self.gate }

    fn body(&self, age: usize) -> u64 {
        if age < self.attack { return smooth(age, self.attack); }
        let t = age - self.attack;
        ONE - (ONE - self.sustain) * smooth(t, self.decay) / ONE
    }

    pub(crate) fn at(&self, age: usize) -> u64 {
        if age >= self.frames { return 0; }
        if age < self.gate { return self.body(age); }
        self.release_from * (ONE - smooth(age - self.gate, self.release - 1)) / ONE
    }
}


// Two-operator phase modulation, commonly called FM synthesis. One
// immutable pair of controls (milli-ratio and milli-radians) and the same
// absolute note phase as an additive partial. Nothing allocates at render.
#[derive(Clone, Copy)]
pub(crate) struct Operator {
    pub ratio_milli: u16,
    pub index_milli: u16,
    bound_order: u8,
    depth: u64,
}

impl Operator {
    pub(crate) fn new(ratio_milli:u16,index_milli:u16)->Result<Self,&'static str> {
        const TURN_MICRORADIANS:u64=6_283_185;
        let depth=(u64::from(index_milli)*(1u64<<32)*1000+TURN_MICRORADIANS/2)/TURN_MICRORADIANS;
        Ok(Self {ratio_milli,index_milli,bound_order: Self::bound(index_milli)?,depth})
    }

    // Bound 2 sum_{j >= n} (I/2)^j / j!. Once terms decrease their
    // ratio only shrinks, so T_n/(1-I/[2(n+1)]) bounds the whole tail.
    // Round every recurrence upward. u16 I/1000 is at most 65.535:
    // each Q40 term < exp(32.768)*2^40 (< 2^88), products fit u128.
    fn bound(index:u16)->Result<u8,&'static str> {
        if index==0 {return Ok(0);}
        const Q:u128=1u128<<40;
        let num=u128::from(index);
        let mut term=Q;
        // At most 65.535 radians: worst right tail satisfies the
        // required bound by j<128 (at j=128 the bound is < 1e-20).
        for n in 1..=128 {
            let d=2000*n as u128;
            term=(term*num+d-1)/d;
            let following=d+2000;
            if following>num && 2*term*following*1_000_000<=Q*(following-num) { return Ok((n-1) as u8); }
        }
        Err("cannot certify FM sideband budget")
    }

    pub(crate) fn band_order(&self)->u8 {self.bound_order}

    pub(crate) fn mod_step(&self, carrier:u64)->u64 {
        (carrier*u64::from(self.ratio_milli)+500)/1000
    }

    pub(crate) fn admit(&self,peak_carrier:u64)->Result<(),&'static str> {
        // Round the bound upward: the actual modulator base step is rounded
        // before multiplying by the bend, which can double its 1/2-step error.
        let mod_upper=(peak_carrier*u64::from(self.ratio_milli)+999)/1000+1;
        let far=peak_carrier+u64::from(self.bound_order)*mod_upper;
        if peak_carrier==0 || far>=(1u64<<31) {
            return Err("FM sidebands cross Nyquist; lower the note, FM ratio or index, or raise the mix rate");
        }
        Ok(())
    }

    pub(crate) fn deviation(&self,sine:i64)->u32 {
        let delta=((sine.unsigned_abs()*self.depth+16_383)/32_767) as i64;
        (if sine<0 {-delta}else{delta}) as u32
    }
}
