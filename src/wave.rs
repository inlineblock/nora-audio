// Bounded RIFF/WAVE layout shared between PCM16 interchange and mastering.
use crate::audio::{Audio, MAX_FRAMES};

fn le16(data: &[u8], offset: usize) -> u16 {
    u16::from_le_bytes([data[offset], data[offset + 1]])
}
fn le32(data: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes([data[offset], data[offset + 1], data[offset + 2], data[offset + 3]])
}
fn tag(data: &[u8], offset: usize, name: &[u8; 4]) -> bool {
    if offset > data.len() || data.len() - offset < 4 { return false; }
    let mut i = 0;
    while i < 4 {
        if data[offset + i] != name[i] { return false; }
        i += 1;
    }
    true
}

#[derive(Clone, Copy)]
pub(crate) enum Format {
    Pcm16,
    Pcm24,
    Float32,
}

impl Format {
    pub(crate) fn bytes(&self) -> u16 {
        match self {
            Self::Pcm16 => 2,
            Self::Pcm24 => 3,
            Self::Float32 => 4,
        }
    }
}


// Byte geometry is independent of any planner, resident buffer or I/O limit.
// The normal renderer and host admission use the same checked RIFF fields.
pub(crate) struct OutputGeometry {
    frames: u32,
    channels: u16,
    format: Format,
    block: u16,
    pcm_bytes: u32,
    padding: u32,
    header_bytes: u32,
    riff_size: u32,
}

impl OutputGeometry {
    pub(crate) fn new(frames:u64,format:Format,channels:u16)->Result<Self,&'static str>{
        if frames==0 || !matches!(channels,1|2){return Err("invalid WAV geometry");}
        let frames=u32::try_from(frames).map_err(|_|"WAV exceeds RIFF size")?;
        let block=format.bytes()*channels;
        let pcm_bytes=frames.checked_mul(u32::from(block)).ok_or("WAV exceeds RIFF size")?;
        let padding=pcm_bytes%2;
        let header_bytes=if matches!(format,Format::Float32){58}else{44};
        let riff_size=pcm_bytes.checked_add(padding+header_bytes-8).ok_or("WAV exceeds RIFF size")?;
        Ok(Self{frames,channels,format,block,pcm_bytes,padding,header_bytes,riff_size})
    }

    pub(crate) fn frame_bytes(&self)->usize{usize::from(self.block)}
    pub(crate) fn padded(&self)->bool{self.padding!=0}
    pub(crate) fn wav_bytes(&self)->u64{u64::from(self.riff_size)+8}
    pub(crate) fn float(&self)->bool{matches!(self.format,Format::Float32)}

    pub(crate) fn write_header(&self,rate:u32,out:&mut Vec<u8>)->Result<(),&'static str>{
        let bytes_per_second=rate.checked_mul(u32::from(self.block)).ok_or("WAV byte rate overflow")?;
        let initial=out.len();
        add(out,b"RIFF");
        add(out,&self.riff_size.to_le_bytes());
        add(out,b"WAVEfmt ");
        add(out,&(if self.float(){18u32}else{16u32}).to_le_bytes());
        add(out,&(if self.float(){3u16}else{1u16}).to_le_bytes());
        add(out,&self.channels.to_le_bytes());
        add(out,&rate.to_le_bytes());
        add(out,&bytes_per_second.to_le_bytes());
        add(out,&self.block.to_le_bytes());
        add(out,&(self.format.bytes()*8).to_le_bytes());
        if self.float(){
            add(out,&0u16.to_le_bytes());
            add(out,b"fact");
            add(out,&4u32.to_le_bytes());
            add(out,&self.frames.to_le_bytes());
        }
        add(out,b"data");
        add(out,&self.pcm_bytes.to_le_bytes());
        debug_assert_eq!(out.len()-initial,self.header_bytes as usize);
        Ok(())
    }
}

// Pure header and integer accounting tests. Hour-sized values never allocate
// PCM or open a file; actual render/parser/decoder/sink limits stay independent.
pub(crate) fn selftest_output_geometry()->Result<(),&'static str>{
    let pcm=OutputGeometry::new(3,Format::Pcm24,1)?;
    let mut header=Vec::new();
    pcm.write_header(48_000,&mut header)?;
    if header.len()!=44 || pcm.wav_bytes()!=54 || !pcm.padded() ||
        le32(&header,4)!=46 || le32(&header,40)!=9 || le32(&header,28)!=144_000 ||
        le16(&header,32)!=3 || le16(&header,34)!=24{
        return Err("odd PCM24 WAV geometry selftest failed");
    }
    let float=OutputGeometry::new(7,Format::Float32,2)?;
    header.clear();
    float.write_header(96_000,&mut header)?;
    if header.len()!=58 || float.wav_bytes()!=114 || float.padded() ||
        !tag(&header,38,b"fact") || le32(&header,46)!=7 || !tag(&header,50,b"data") ||
        le32(&header,54)!=56 || le32(&header,4)!=106{
        return Err("float WAV geometry selftest failed");
    }
    let one=OutputGeometry::new(172_800_000,Format::Pcm24,2)?;
    let two=OutputGeometry::new(345_600_000,Format::Pcm24,2)?;
    // First complete even-byte stereo 32f geometry above the RIFF size fence.
    let last_float=(u64::from(u32::MAX)-50)/8;
    if one.wav_bytes()!=1_036_800_044 || two.wav_bytes()!=2_073_600_044 ||
        one.frame_bytes()!=6 || OutputGeometry::new(last_float,Format::Float32,2).is_err() ||
        OutputGeometry::new(last_float+1,Format::Float32,2).is_ok() ||
        OutputGeometry::new(u64::MAX,Format::Pcm24,2).is_ok(){
        return Err("wide WAV geometry selftest failed");
    }
    Ok(())
}


pub(crate) struct Layout {
    pub rate: u32,
    pub channels: u16,
    pub format: Format,
    pub offset: usize,
    pub sample_bytes: usize,
}

impl Layout {
    pub(crate) fn frame_bytes(&self) -> usize { self.channels as usize * self.format.bytes() as usize }
    pub(crate) fn frames(&self) -> usize { self.sample_bytes / self.frame_bytes() }
}

pub(crate) fn layout(data: &[u8]) -> Result<Layout, &'static str> {
    scan_layout(data.len(), |offset, bytes| {
        let end = offset.checked_add(bytes.len()).ok_or("invalid WAV read")?;
        let page = data.get(offset..end).ok_or("truncated WAV")?;
        for (out, input) in bytes.iter_mut().zip(page.iter()) { *out = *input; }
        Ok(())
    })
}

// Use exactly the same structural rules for in-memory and seek-backed WAV.
// Only headers are read until the caller has range and memory budgets.
pub(crate) fn scan_layout(
    length: usize, mut read: impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>,
) -> Result<Layout, &'static str> {
    let mut header = [0u8; 12];
    if length < header.len() { return Err("not RIFF/WAVE"); }
    read(0, &mut header)?;
    if !tag(&header, 0, b"RIFF") || !tag(&header, 8, b"WAVE") { return Err("not RIFF/WAVE"); }
    let riff_size = le32(&header, 4) as usize;
    if riff_size < 4 || riff_size > length - 8 { return Err("invalid RIFF length"); }
    let end = riff_size + 8;
    let mut offset = 12;
    let mut rate: u32 = 0;
    let mut channels: u16 = 0;
    let mut sample_offset: usize = 0;
    let mut sample_bytes: usize = 0;
    let mut format = None;
    let mut found_data = false;
    let mut count = 0;
    let mut chunk = [0u8; 8];
    while offset < end {
        count += 1;
        if count > 4096 { return Err("too many WAV chunks"); }
        if end - offset < chunk.len() { return Err("truncated chunk header"); }
        read(offset, &mut chunk)?;
        let size = le32(&chunk, 4) as usize;
        let start = offset + chunk.len();
        if size > end - start { return Err("truncated chunk"); }
        if tag(&chunk, 0, b"fmt ") {
            if format.is_some() || size < 16 { return Err("bad WAV format"); }
            let mut fmt = [0u8; 40];
            let read_size = size.min(fmt.len());
            read(start, &mut fmt[..read_size])?;
            let mut kind = le16(&fmt, 0);
            channels = le16(&fmt, 2);
            rate = le32(&fmt, 4);
            let bits = le16(&fmt, 14);
            if kind == 0xfffe {
                // KSDATAFORMAT_SUBTYPE_PCM or IEEE_FLOAT, full valid bits.
                if size < 40 || le16(&fmt, 16) < 22
                    || le16(&fmt, 16) as usize > size - 18
                    || le16(&fmt, 18) != bits
                    || &fmt[26..40] != b"\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71" {
                    return Err("unsupported extensible WAV subtype or bit packing");
                }
                let mask = le32(&fmt, 20);
                if mask != 0 && !(channels == 1 && mask == 4) && !(channels == 2 && mask == 3) {
                    return Err("unsupported extensible WAV channel mask");
                }
                kind = le16(&fmt, 24);
            }
            let packing = match (kind, bits) {
                (1, 16) => Format::Pcm16,
                (1, 24) => Format::Pcm24,
                (3, 32) => Format::Float32,
                _ => return Err("expected PCM16, packed PCM24 or IEEE Float32 WAV"),
            };
            if (channels != 1 && channels != 2) || rate < 8000 || rate > 96000 {
                return Err("expected mono or stereo WAV at 8–96 kHz");
            }
            let align = channels * packing.bytes();
            if le16(&fmt, 12) != align
                || le32(&fmt, 8) != rate * align as u32 {
                return Err("expected mono or stereo WAV with valid rate and block alignment");
            }
            format = Some(packing);
        } else if tag(&chunk, 0, b"data") {
            if found_data { return Err("multiple data chunks"); }
            found_data = true;
            sample_offset = start;
            sample_bytes = size;
        }
        offset = start + size;
        if size % 2 == 1 {
            if offset == end { return Err("missing chunk padding"); }
            offset += 1;
        }
    }
    let format = format.ok_or("missing WAV format")?;
    if !found_data { return Err("missing WAV samples"); }
    let width = channels as usize * format.bytes() as usize;
    if sample_bytes % width != 0 || sample_bytes / width > MAX_FRAMES {
        return Err("invalid or oversized PCM data");
    }
    Ok(Layout { rate, channels, format, offset: sample_offset, sample_bytes })
}

pub(crate) fn decode_pcm16(data: &[u8], layout: &Layout) -> Audio {
    let mut samples: Vec<i16> = Vec::with_capacity(layout.sample_bytes / 2);
    let mut pos = layout.offset;
    while pos < layout.offset + layout.sample_bytes {
        samples.push(i16::from_le_bytes([data[pos], data[pos + 1]]));
        pos += 2;
    }
    Audio { sample_rate: layout.rate, channels: layout.channels, samples }
}

pub fn decode(data: &[u8]) -> Result<Audio, &'static str> {
    let layout = layout(data)?;
    if !matches!(&layout.format, Format::Pcm16) {
        return Err("PCM16 interchange requires PCM16 WAV");
    }
    Ok(decode_pcm16(data, &layout))
}

pub(crate) fn add(out: &mut Vec<u8>, bytes: &[u8]) {
    for byte in bytes { out.push(*byte); }
}

pub fn encode(audio: &Audio) -> Vec<u8> {
    let size = (audio.samples.len() * 2) as u32;
    let mut out: Vec<u8> = Vec::with_capacity(size as usize + 44);
    add(&mut out, b"RIFF");
    add(&mut out, &(size + 36).to_le_bytes());
    add(&mut out, b"WAVEfmt ");
    add(&mut out, &16u32.to_le_bytes());
    add(&mut out, &1u16.to_le_bytes());
    add(&mut out, &audio.channels.to_le_bytes());
    add(&mut out, &audio.sample_rate.to_le_bytes());
    add(&mut out, &(audio.sample_rate * audio.channels as u32 * 2).to_le_bytes());
    add(&mut out, &(audio.channels * 2).to_le_bytes());
    add(&mut out, &16u16.to_le_bytes());
    add(&mut out, b"data");
    add(&mut out, &size.to_le_bytes());
    for sample in &audio.samples {
        add(&mut out, &sample.to_le_bytes());
    }
    out
}
