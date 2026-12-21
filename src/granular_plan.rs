// Source-only pure scheduling for a reusable recorded-source grain carrier.
// Actual DSP stays in one existing scoped source reader, pitch/resampler,
// held-note gain/envelope, and bus mixer. No file opens or spectral model.
#[derive(Clone, Copy)]
pub(crate) struct Spec {
    pub(crate) grain_ms:u32,
    pub(crate) hop_ms:u32,
    pub(crate) scan_milli:i32,
    pub(crate) scatter_ms:u32,
    pub(crate) seed:u64,
}

#[derive(Clone, Copy)]
pub(crate) struct Grain {
    pub(crate) note_offset:usize,
    pub(crate) source_start:usize,
    pub(crate) length:usize,
    pub(crate) window_frames:usize,
}

// Caller's existing scoped, once-prepared source phase landmarks can
// choose a nearby valid center; the same Grain remains a range-read placement.
#[derive(Clone,Copy)]
pub(crate) struct CenterRequest {
    pub(crate) source_guess:usize,
    pub(crate) source_lo:usize,
    pub(crate) source_hi:usize,
    pub(crate) absolute_note_age:usize,
}

#[derive(Clone, Copy)]
pub(crate) struct Bound {
    pub(crate) weighted_work:usize,
    pub(crate) resample_work:usize,
    pub(crate) source_visits:usize,
    pub(crate) overlap_upper:usize,
    pub(crate) live_pcm_bytes_upper:usize,
}

#[derive(Clone, Copy)]
pub(crate) struct Plan {
    grain:usize,
    hop:usize,
    authored_gate:usize,
    end:usize,
    source_clock: u32,
    mix_clock:u32,
    raw_positions:usize,
    block:usize,
    halo:usize,
    scatter:i64,
    scan:i32,
    seed:u64,
    pub(crate) bound:Bound,
}

fn as_usize(a:u128)->Result<usize,&'static str> {
    usize::try_from(a).map_err(|_|"granular work/frame range exceeds platform")
}
fn frames(rate:u32,ms:u32)->Result<usize,&'static str> {
    as_usize((u128::from(rate)*u128::from(ms)+500)/1000)
}
fn ceil_div(a:u128,b:u128)->u128 { if a==0 {0}else{1+(a-1)/b} }

impl Plan {
    pub(crate) fn new(spec:Spec,source_frames:usize,source_clock:u32,mix_clock:u32,
        maximum_pitch_clock:u32,authored_gate:usize,end:usize,filter_halo:usize,
        channels:usize,block:usize,phase_seek_ops:usize,work_budget:usize,read_budget:usize,peak_mem:usize)
        ->Result<Self,&'static str> {
        if source_clock==0 || mix_clock==0 || maximum_pitch_clock==0 ||
           authored_gate==0 || end==0 || channels==0 || block==0 {
            return Err("invalid granular source or note extent");
        }
        let grain=frames(mix_clock,spec.grain_ms)?;
        let hop=frames(mix_clock,spec.hop_ms)?;
        if grain<4 || hop==0 || hop>=grain-1 {return Err("granular grains must have at least four frames and a shared interior");}
        // Physical playback reach uses the peak note pitch only. The
        // recording sample rate governs scan movement, not pitch work.
        let fastest=maximum_pitch_clock;
        let farthest=as_usize(ceil_div(grain as u128*u128::from(fastest),u128::from(mix_clock)))?;
        let reachable=farthest.checked_add(filter_halo.checked_mul(2).ok_or("granular halo overflow")?)
            .ok_or("granular reach exceeds input range")?;
        if reachable>source_frames {return Err("grain plus maximum pitch/filter support does not fit recording");}
        let overlap=as_usize(ceil_div(grain as u128,hop as u128))?;
        let output_end=end as u128;
        let segment_blocks=1+ceil_div(output_end,block as u128);
        let grain_visits_upper=overlap as u128*output_end;
        // Charge boundary rereads for each simultaneously active grain as
        // well as decoded contributions. Reads are ranges on existing Source.
        let centers=ceil_div(output_end,hop as u128)+overlap as u128*segment_blocks;
        let halo_reads=2*filter_halo as u128*centers;
        let input_reads=as_usize((ceil_div(grain_visits_upper*u128::from(fastest),u128::from(mix_clock))+halo_reads)
                                 *channels as u128)?;
        // Global job plans also charge decoded/banked input once. This
        // physical block term includes the Q20 sample window and normalized
        // overlap-add's actual i128/i64 accumulator layout.
        let input_window=ceil_div((block.min(grain))as u128*u128::from(fastest),u128::from(mix_clock))
            +2*filter_halo as u128;
        let peak_bytes=as_usize(input_window*channels as u128*8
            + output_end.min(block as u128)*core::mem::size_of::<(i128,i64)>()as u128)?;
        // Keep tap work in the shared resampler lane. Do not charge it
        // again as synthesis, or inherit the legacy finite-carrier CPU
        // budget for an otherwise inexpensive note at non-unity pitch.
        let taps=if filter_halo==0{0}else{2*filter_halo as u128+1};
        let filter_work=as_usize(grain_visits_upper*taps*channels as u128)?;
        let weights_work=as_usize(grain_visits_upper*(32+8*channels as u128)
            + centers*phase_seek_ops as u128)?;
        let combined=weights_work.checked_add(filter_work).ok_or("granular operation budget exceeds platform")?;
        if combined>work_budget || input_reads>read_budget || peak_bytes>peak_mem {
            return Err("granular overlaps exceed proportional work or source-window budget");
        }
        let scatter=i64::try_from(frames(source_clock,spec.scatter_ms)?).map_err(|_|"granular scatter range exceeded")?;
        let raw_positions=(source_frames-reachable).checked_add(1).ok_or("granular source range exceeds platform")?;
        Ok(Self{grain,hop,authored_gate,end,source_clock,mix_clock,raw_positions,block,halo:filter_halo,
            scatter,scan:spec.scan_milli,seed:spec.seed,
            bound:Bound{weighted_work:weights_work,resample_work:filter_work,source_visits:input_reads,
                         overlap_upper:overlap,live_pcm_bytes_upper:peak_bytes}})
    }

    fn source_at(&self,slot:usize,launch:usize)->usize {
        let mut x=self.seed.wrapping_add((slot as u64).wrapping_mul(0x9e3779b97f4a7c15));
        x=(x^(x>>30)).wrapping_mul(0xbf58476d1ce4e5b9);
        x=(x^(x>>27)).wrapping_mul(0x94d049bb133111eb);
        x^=x>>31;
        let span=2*self.scatter as i128+1;
        let scatter=x as i128%span-self.scatter as i128;
        // A fresh scan speed does not change note pitch; the caller resolves
        // normal inside-grain phase with the existing pitch clock and filter.
        let top=launch.min(self.authored_gate) as i128*i128::from(self.source_clock)*i128::from(self.scan);
        let scan=top.div_euclid(i128::from(self.mix_clock)*1000);
        (scan+scatter).rem_euclid(self.raw_positions as i128)as usize+self.halo
    }

    pub(crate) fn select_center(&self,mut grain:Grain,maximum_displacement:usize,
        choose:impl FnOnce(CenterRequest)->Result<usize,&'static str>) ->Result<Grain,&'static str> {
        let nominal=grain.source_start;
        let lo=nominal.saturating_sub(maximum_displacement).max(self.halo);
        let hi=nominal.saturating_add(maximum_displacement).min(self.halo+self.raw_positions-1);
        let center=choose(CenterRequest{source_guess:nominal,source_lo:lo,source_hi:hi,
                                       absolute_note_age:grain.note_offset})?;
        if center<lo || center>hi {return Err("granular phase center outside admitted source support");}
        grain.source_start=center;
        Ok(grain)
    }

    pub(crate) fn affected(&self,first:usize,frames:usize,
        mut use_piece:impl FnMut(Grain)->Result<(),&'static str>)
        ->Result<(),&'static str> {
        if frames==0 || first>=self.end || frames>self.end-first || frames>self.block {return Err("granular block outside admitted note");}
        let from=usize::try_from(ceil_div(first.saturating_sub(self.grain-1)as u128,self.hop as u128))
            .map_err(|_|"granular first slot exceeds platform")?;
        let to=(first+frames-1)/self.hop;
        for slot in from..=to {
            let start=slot*self.hop;
            let length=self.grain.min(self.end-start);
            use_piece(Grain{note_offset:start,source_start:self.source_at(slot,start),length,window_frames:self.grain})?;
        }
        Ok(())
    }
}


// One shared sample-domain fade weight. No per-grain renormalized output;
// the existing carrier can sum and divide by all intersecting weights.
pub(crate) fn weight(length:usize,age:usize,sine:&impl Fn(u32)->i64)->u32 {
    if length<4 || age==0 || age>=length-1 {return 0;}
    let phase=(((age as u128)<<31)/(length-1)as u128)as u32;
    let p=sine(phase);
    ((p*p*(1<<20)+536_838_144)/(32767i64*32767i64)) as u32
}
