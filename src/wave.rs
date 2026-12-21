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
