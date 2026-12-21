// Standalone, bounded native FLAC ingest. RFC 9639 sections 8.2 and 9.
// This never decodes an Ogg/MP4 transport, follows metadata links or writes a file.
use crate::{audio, master, wave};

pub(crate) const MAX_INPUT: usize = 16 * 1024 * 1024;
const MAX_METADATA_BYTES: usize = 1024 * 1024;
const MAX_METADATA_BLOCKS: usize = 128;
const MAX_BLOCK: usize = 16_384;
const MAX_CODED_FRAMES: usize = 262_144;
// Full validation on the opened source establishes positions once. Frame
// coding bounds CPU independently of the size of a decoded output window.
pub(crate) const STREAM_WORK: usize = 8_000_000_000;
pub(crate) const IO_BYTES: usize = 64 * 1024;
pub(crate) const CACHE_FRAMES: usize = 8;
pub(crate) const CACHE_BYTES: usize = CACHE_FRAMES * MAX_BLOCK * 2 * 8;
pub(crate) const SCRATCH_BYTES: usize = IO_BYTES + MAX_BLOCK * 2 * 8;

pub(crate) const MAX_DECODE_WORK: usize = 64_000_000;
pub(crate) const MAX_JOB_DECODE_WORK: usize = 128_000_000;
pub(crate) const MIN_INPUT: usize = 42;
const BAD_HEADER: &str = "invalid FLAC metadata or frame header";
const BAD_DATA: &str = "invalid or truncated FLAC audio frame";
const UNSUPPORTED: &str = "expected native FLAC, mono/stereo 16/24-bit at 8–96 kHz";


pub(crate) struct Layout {
    pub first_frame: usize,
    pub frames: usize,
    pub rate: u32,
    pub channels: u16,
    bits: usize,
    block_min: usize,
    block_max: usize,
}

impl Layout {
    pub(crate) fn format(&self) -> wave::Format {
        if self.bits == 16 { wave::Format::Pcm16 } else { wave::Format::Pcm24 }
    }

    pub(crate) fn index_bytes(&self) -> usize {
        let upper = ((self.frames - 1) / self.block_min + 1).min(MAX_CODED_FRAMES);
        upper * core::mem::size_of::<Position>()
    }

    pub(crate) fn decoded_bytes(&self, frames: usize) -> usize {
        let resident_width = if self.bits == 16 { 2 } else { 8 };
        frames * self.channels as usize * resident_width
    }
}

// STREAMINFO and the four-byte block envelopes only. Tags, pictures, seek
// tables, frame payload, and per-frame CRCs are not read by the scanner.
pub(crate) fn scan_layout(
    length: usize, mut read: impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>,
) -> Result<Layout, &'static str> {
    if length > MAX_INPUT { return Err("FLAC input exceeds 16 MiB"); }
    if length < MIN_INPUT { return Err(UNSUPPORTED); }
    let mut data = [0u8; MIN_INPUT];
    read(0, &mut data)?;
    if &data[..4] != b"fLaC" { return Err(UNSUPPORTED); }
    if data[4] & 127 != 0 || &data[5..8] != b"\0\0\x22" { return Err(BAD_HEADER); }
    let block_min = u16::from_be_bytes([data[8], data[9]]) as usize;
    let block_max = u16::from_be_bytes([data[10], data[11]]) as usize;
    if block_min < 16 || block_min > block_max || block_max > MAX_BLOCK { return Err(BAD_HEADER); }
    let settings = u64::from_be_bytes([data[18], data[19], data[20], data[21], data[22], data[23], data[24], data[25]]);
    let rate = (settings >> 44) as u32;
    let channels = ((settings >> 41) & 7) as u16 + 1;
    let bits = ((settings >> 36) & 31) as usize + 1;
    if !(8000..=96000).contains(&rate) || channels > 2 || (bits != 16 && bits != 24) { return Err(UNSUPPORTED); }
    let frames = (settings & ((1u64 << 36) - 1)) as usize;
    if frames == 0 || frames > audio::MAX_FRAMES { return Err("FLAC requires a known bounded sample count"); }
    let mut first = MIN_INPUT;
    let mut last = data[4] & 128 != 0;
    let mut count = 1;
    let mut chunk = [0u8; 4];
    while !last {
        if count >= MAX_METADATA_BLOCKS || length - first < 4 { return Err(BAD_HEADER); }
        read(first, &mut chunk)?;
        let marker = chunk[0];
        let kind = marker & 127;
        if kind == 0 || kind == 127 { return Err(BAD_HEADER); }
        let size = u32::from_be_bytes([0, chunk[1], chunk[2], chunk[3]]) as usize;
        first += 4;
        if size > length - first || first + size > MAX_METADATA_BYTES { return Err(BAD_HEADER); }
        first += size;
        last = marker & 128 != 0;
        count += 1;
    }
    if first == length { return Err(BAD_DATA); }
    Ok(Layout { first_frame: first, frames, rate, channels, bits, block_min, block_max })
}

// A refill advances in source-relative offsets, never by pathname. Starting
// a buffer at the requested byte avoids reading a preceding skipped tag/body.

struct Input<'a, F> {
    length: usize,
    slice: &'a [u8],
    offset: usize,
    bytes: Vec<u8>,
    fetch: Option<F>,
}

impl<F: FnMut(usize, &mut [u8]) -> Result<(), &'static str>> Input<'_, F> {
    fn get(&mut self, at: usize) -> Result<u8, &'static str> {
        if at >= self.length { return Err(BAD_DATA); }
        if let Some(fetch) = &mut self.fetch {
            if at < self.offset || at - self.offset >= self.bytes.len() {
                self.offset = at;
                self.bytes.resize(IO_BYTES.min(self.length - at), 0);
                fetch(at, &mut self.bytes)?;
            }
            return Ok(self.bytes[at - self.offset]);
        }
        Ok(self.slice[at])
    }
}


struct Bits<'a,'b,F> {
    data: &'a mut Input<'b,F>,
    checks: &'a Checks,
    byte: usize,
    used: u32,
    header_crc: Option<u8>,
    frame_crc: u16,
}

impl<F: FnMut(usize, &mut [u8]) -> Result<(), &'static str>> Bits<'_, '_, F> {
    fn tick(&mut self, byte: u8) {
        if let Some(crc) = self.header_crc {
            self.header_crc = Some(self.checks.small[(crc ^ byte) as usize]);
        }
        self.frame_crc = (self.frame_crc << 8) ^ self.checks.wide[((self.frame_crc >> 8) as u8 ^ byte) as usize];
        self.byte += 1;
    }

    fn get(&mut self, mut n: u32) -> Result<u32, &'static str> {
        let mut value = 0u32;
        while n != 0 {
            let byte = self.data.get(self.byte)?;
            let take = n.min(8 - self.used);
            let shift = 8 - self.used - take;
            value = (value << take) | (((byte as u32) >> shift) & ((1u32 << take) - 1));
            self.used += take;
            if self.used == 8 { self.used = 0; self.tick(byte); }
            n -= take;
        }
        Ok(value)
    }

    fn signed(&mut self, n: u32) -> Result<i64, &'static str> {
        if n == 0 { return Ok(0); }
        let x = self.get(n)? as i64;
        let sign = 1i64 << (n - 1);
        Ok((x ^ sign) - sign)
    }

    fn unary(&mut self, cap: u32) -> Result<u32, &'static str> {
        let mut zeros = 0u32;
        while self.used != 0 {
            if self.get(1)? != 0 { return Ok(zeros); }
            if zeros == cap { return Err(BAD_DATA); }
            zeros += 1;
        }
        loop {
            let b = self.data.get(self.byte)?;
            if b != 0 {
                let n = b.leading_zeros();
                if n > cap - zeros { return Err(BAD_DATA); }
                self.used = n + 1;
                if self.used == 8 { self.used = 0; self.tick(b); }
                return Ok(zeros + n);
            }
            if cap - zeros < 8 { return Err(BAD_DATA); }
            self.tick(b);
            zeros += 8;
        }
    }

    fn coded_number(&mut self) -> Result<usize, &'static str> {
        let first = self.get(8)? as u8;
        if first < 128 { return Ok(first as usize); }
        let count = (!first).leading_zeros();
        if count < 2 || count > 7 { return Err(BAD_HEADER); }
        let mut value = (first & ((1u8 << (7 - count)) - 1)) as usize;
        let mut i = 1;
        while i < count {
            let next = self.get(8)?;
            if next & 192 != 128 { return Err(BAD_HEADER); }
            value = (value << 6) | (next as usize & 63);
            i += 1;
        }
        let minimum = if count == 2 { 128 } else { 1usize << (5 * count - 4) };
        if value < minimum { return Err(BAD_HEADER); }
        Ok(value)
    }
}


struct Checks { small: [u8; 256], wide: [u16; 256] }

impl Checks {
    fn new() -> Self {
        let mut small = [0u8; 256];
        let mut wide = [0u16; 256];
        let mut i = 0;
        while i < 256 {
            let mut a = i as u8;
            let mut b = (i as u16) << 8;
            let mut j = 0;
            while j < 8 {
                a = (a << 1) ^ if a & 128 == 0 { 0 } else { 0x07 };
                b = (b << 1) ^ if b & 0x8000 == 0 { 0 } else { 0x8005 };
                j += 1;
            }
            small[i] = a;
            wide[i] = b;
            i += 1;
        }
        Self { small, wide }
    }


}

fn rate(bits: &mut Bits<'_, '_, impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>>, code: u32, fallback: u32) -> Result<u32, &'static str> {
    Ok(match code {
        0 => fallback, 1 => 88200, 2 => 176400, 3 => 192000, 4 => 8000,
        5 => 16000, 6 => 22050, 7 => 24000, 8 => 32000, 9 => 44100,
        10 => 48000, 11 => 96000,
        12 => bits.get(8)? * 1000, 13 => bits.get(16)?, 14 => bits.get(16)? * 10,
        _ => return Err(BAD_HEADER),
    })
}


struct Frame { block: usize, assign: u32, variable: bool, number: usize }

fn frame_header(bits: &mut Bits<'_, '_, impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>>, head: &Layout) -> Result<Frame, &'static str> {
    bits.header_crc = Some(0);
    bits.frame_crc = 0;
    if bits.get(15)? != 0x7ffc { return Err(BAD_HEADER); }
    let variable = bits.get(1)? != 0;
    let block_code = bits.get(4)?;
    let rate_code = bits.get(4)?;
    let assign = bits.get(4)?;
    let depth = match bits.get(3)? { 0 => head.bits, 4 => 16, 6 => 24, _ => return Err(UNSUPPORTED) };
    if bits.get(1)? != 0 || depth != head.bits { return Err(BAD_HEADER); }
    if (head.channels == 1 && assign != 0) || (head.channels == 2 && assign != 1 && !(8..=10).contains(&assign)) {
        return Err(BAD_HEADER);
    }
    let number = bits.coded_number()?;
    let block = match block_code {
        0 => return Err(BAD_HEADER),
        1 => 192,
        2..=5 => 144usize << block_code,
        6 => bits.get(8)? as usize + 1,
        7 => bits.get(16)? as usize + 1,
        _ => 1usize << block_code,
    };
    if block > head.block_max || rate(bits, rate_code, head.rate)? != head.rate { return Err(BAD_HEADER); }
    let expected = bits.header_crc.take().ok_or(BAD_HEADER)?;
    if bits.get(8)? as u8 != expected { return Err("FLAC frame header CRC mismatch"); }
    Ok(Frame { block, assign, variable, number })
}

fn inside(x: i64, depth: u32) -> Result<i64, &'static str> {
    let hi = 1i64 << (depth - 1);
    if x < -hi || x >= hi { return Err("FLAC decoded sample is outside declared bit depth"); }
    Ok(x)
}

fn partition_data(
    bits: &mut Bits<'_, '_, impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>>, out: &mut [i64], depth: u32, order: usize,
    coefficients: &[i64; 32], shift: u32,
) -> Result<(), &'static str> {
    let rice_bits = match bits.get(2)? { 0 => 4, 1 => 5, _ => return Err(BAD_DATA) };
    let order_partition = bits.get(4)?;
    if order_partition > 8 { return Err("FLAC Rice partition order exceeds 8"); }
    let partitions = 1usize << order_partition;
    let len = out.len() / partitions;
    if len <= order || len * partitions != out.len() { return Err(BAD_DATA); }
    let escape = (1u32 << rice_bits) - 1;
    let mut pos = order;
    let mut p = 0;
    while p < partitions {
        let k = bits.get(rice_bits)?;
        let raw = if k == escape { bits.get(5)? } else { 0 };
        let end = (p + 1) * len;
        while pos < end {
            let residual = if k == escape {
                bits.signed(raw)?
            } else {
                let q = bits.unary(0xffff_fffe >> k)?;
                let folded = (q << k) | bits.get(k)?;
                if folded == 0xffff_ffff { return Err(BAD_DATA); }
                if folded & 1 == 0 { (folded >> 1) as i64 } else { -1 - (folded >> 1) as i64 }
            };
            // Warmup/reconstructed samples are at most 25 bits; 32 signed
            // 15-bit coefficients fit with >17 spare accumulator bits.
            let mut prediction = 0i64;
            let mut c = 0;
            while c < order {
                prediction += coefficients[c] * out[pos - c - 1];
                c += 1;
            }
            out[pos] = inside((prediction >> shift) + residual, depth)?;
            pos += 1;
        }
        p += 1;
    }
    Ok(())
}

fn subframe(bits: &mut Bits<'_, '_, impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>>, out: &mut [i64], depth: u32, work: &mut usize) -> Result<(), &'static str> {
    let header = bits.get(8)?;
    if header & 128 != 0 { return Err(BAD_DATA); }
    let kind = (header >> 1) & 63;
    let wasted = if header & 1 != 0 {
        if depth == 1 { return Err(BAD_DATA); }
        bits.unary(depth - 2)? + 1
    } else { 0 };
    let packed_depth = depth - wasted;
    let block = out.len();
    let order = match kind {
        0 | 1 => 0,
        8..=12 => (kind - 8) as usize,
        32..=63 => (kind - 31) as usize,
        _ => return Err(BAD_DATA),
    };
    if order >= block { return Err(BAD_DATA); }
    let cost = block * (order + 1);
    if cost > *work { return Err("FLAC decode work limit exceeded"); }
    *work -= cost;
    if kind == 0 {
        let n = bits.signed(packed_depth)?;
        for value in out.iter_mut() { *value = n << wasted; }
        return Ok(());
    }
    if kind == 1 {
        for value in out.iter_mut() { *value = bits.signed(packed_depth)? << wasted; }
        return Ok(());
    }
    let mut coeff = [0i64; 32];
    for value in &mut out[..order] { *value = bits.signed(packed_depth)?; }
    let shift;
    if kind <= 12 {
        let fixed = match order { 0 => [0, 0, 0, 0], 1 => [1, 0, 0, 0],
            2 => [2, -1, 0, 0], 3 => [3, -3, 1, 0], _ => [4, -6, 4, -1] };
        let mut i = 0;
        while i < order { coeff[i] = fixed[i]; i += 1; }
        shift = 0;
    } else {
        let precision = bits.get(4)? + 1;
        let signed_shift = bits.signed(5)?;
        if precision > 15 || signed_shift < 0 { return Err(BAD_DATA); }
        shift = signed_shift as u32;
        for value in &mut coeff[..order] { *value = bits.signed(precision)?; }
    }
    partition_data(bits, out, packed_depth, order, &coeff, shift)?;
    if wasted != 0 {
        for value in out.iter_mut() { *value <<= wasted; }
    }
    Ok(())
}

// Reuse predictor scratch for every frame in a pass. Transform directly
// into the requested PCM representation after validating channel bounds.

struct Scratch { left: Vec<i64>, right: Vec<i64>, checks: Checks }

impl Scratch {
    fn new(head: &Layout) -> Self {
        let left = vec![0; head.block_max];
        let right = if head.channels == 2 { vec![0; head.block_max] } else { Vec::new() };
        Self { left, right, checks: Checks::new() }
    }
}

fn decode_frame(
    bits: &mut Bits<'_, '_, impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>>, head: &Layout, frame: &Frame, left: &mut [i64], right: &mut [i64],
    work: &mut usize, keep_lo: usize, keep_hi: usize, append: &mut impl FnMut(i64),
) -> Result<(), &'static str> {
    let depth = head.bits as u32;
    let a_depth = if frame.assign == 9 { depth + 1 } else { depth };
    let b_depth = if frame.assign == 8 || frame.assign == 10 { depth + 1 } else { depth };
    subframe(bits, &mut left[..frame.block], a_depth, work)?;
    if head.channels == 2 { subframe(bits, &mut right[..frame.block], b_depth, work)?; }
    if bits.used != 0 {
        let pad = 8 - bits.used;
        if bits.get(pad)? != 0 { return Err(BAD_DATA); }
    }
    let expected = bits.frame_crc;
    if bits.get(16)? as u16 != expected { return Err("FLAC frame data CRC mismatch"); }
    let mut i = 0;
    while i < frame.block {
        let a = left[i];
        let keep = keep_lo <= i && i < keep_hi;
        if head.channels == 1 {
            if keep { append(a); }
        } else {
            let b = right[i];
            let pair = match frame.assign {
                8 => (a, a - b),
                9 => (a + b, b),
                10 => (a + (b >> 1) + (b & 1), a - (b >> 1)),
                _ => (a, b),
            };
            let a = inside(pair.0, depth)?;
            let b = inside(pair.1, depth)?;
            if keep { append(a); append(b); }
        }
        i += 1;
    }
    Ok(())
}

#[derive(Clone, Copy)]
struct Position { offset: u32, sample: u32 }

fn decode_frames(
    data: &mut Input<'_, impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>>, head: &Layout, first: usize, keep_lo: usize, keep_hi: usize,
    work: &mut usize, check: &impl Fn() -> Result<(), &'static str>,
    mut remember: impl FnMut(Position) -> Result<(), &'static str>, mut append: impl FnMut(i64),
) -> Result<(), &'static str> {
    let mut scratch = Scratch::new(head);
    let mut bits = Bits { data, checks: &scratch.checks, byte: first, used: 0, header_crc: None, frame_crc: 0 };
    let mut done = 0usize;
    let mut index = 0usize;
    let mut variable = false;
    let mut fixed_block = 0;
    while done < head.frames {
        check()?;
        if index >= MAX_CODED_FRAMES { return Err("too many FLAC frames"); }
        let begin = bits.byte;
        let frame = frame_header(&mut bits, head)?;
        if index == 0 { variable = frame.variable; fixed_block = frame.block; }
        let is_last = frame.block == head.frames - done;
        if frame.variable != variable || frame.number != if variable { done } else { index } {
            return Err("FLAC frame numbers are not consecutive");
        }
        if frame.block > head.frames - done || (!is_last && frame.block < head.block_min)
            || (!variable && (frame.block > fixed_block || (!is_last && frame.block != fixed_block))) {
            return Err("FLAC frame block disagrees with stream sample count");
        }
        decode_frame(&mut bits, head, &frame, &mut scratch.left, &mut scratch.right, work,
            keep_lo.saturating_sub(done), keep_hi.saturating_sub(done), &mut append)?;
        remember(Position { offset: begin as u32, sample: done as u32 })?;
        done += frame.block;
        index += 1;
    }
    if bits.byte != bits.data.length { return Err("trailing bytes after declared FLAC samples"); }
    Ok(())
}


enum Pcm { Narrow(Vec<i16>), Wide(Vec<i64>) }

impl Pcm {
    fn new(head: &Layout, count: usize) -> Self {
        let samples = count * head.channels as usize;
        if head.bits == 16 { Self::Narrow(Vec::with_capacity(samples)) } else { Self::Wide(Vec::with_capacity(samples)) }
    }

    fn push(&mut self, sample: i64) {
        match self {
            Self::Narrow(out) => out.push(sample as i16),
            Self::Wide(out) => out.push(sample * master::PCM24_STEP_Q20),
        }
    }

    fn into_source(self, head: &Layout) -> master::SourceAudio {
        match self {
            Self::Narrow(samples) => master::SourceAudio::Pcm16(audio::Audio { sample_rate: head.rate, channels: head.channels, samples }),
            Self::Wide(samples) => master::pcm24_source_q20(head.rate, head.channels, samples),
        }
    }
}

pub(crate) fn decode(data: &[u8], resident_left: usize) -> Result<master::SourceAudio, &'static str> {
    let head = scan_layout(data.len(), |offset, bytes| {
        let source = data.get(offset..offset + bytes.len()).ok_or(BAD_HEADER)?;
        for (out, input) in bytes.iter_mut().zip(source.iter()) { *out = *input; }
        Ok(())
    })?;
    let mut work = MAX_DECODE_WORK;
    decode_window(&data[head.first_frame..], &head, 0, head.frames, resident_left, &mut work, &|| Ok(()))
}

// Validate the whole stream's CRCs even for an audition window; keep only
// selected PCM. Charge work already attempted, including a rejected decode.
pub(crate) fn decode_window(
    data: &[u8], head: &Layout, start: usize, count: usize, resident_left: usize,
    job_work: &mut usize, check: &impl Fn() -> Result<(), &'static str>,
) -> Result<master::SourceAudio, &'static str> {
    if start > head.frames || count > head.frames - start { return Err("window outside FLAC frame range"); }
    if head.decoded_bytes(count) > resident_left { return Err("FLAC decoded audio exceeds resident limit"); }
    let limit = (*job_work).min(MAX_DECODE_WORK);
    let mut work = limit;
    let mut input = Input { length: data.len(), slice: data, offset: 0, bytes: Vec::new(), fetch: None::<fn(usize, &mut [u8]) -> Result<(), &'static str>> };
    let mut pcm = Pcm::new(head, count);
    let result = decode_frames(&mut input, head, 0, start, start + count, &mut work, check, |_| Ok(()), |sample| pcm.push(sample));
    *job_work -= limit - work;
    result.map(|_| pcm.into_source(head))
}

/// A standalone exact window scan. Validates CRCs from beginning to end even
/// for a tail audition, without allocating the whole encoded input or PCM.
pub(crate) fn decode_source_window(
    length: usize, head: &Layout, start: usize, count: usize,
    job_work: &mut usize, check: &impl Fn() -> Result<(), &'static str>,
    mut fetch: impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>,
) -> Result<master::SourceAudio, &'static str> {
    let limit = (*job_work).min(MAX_DECODE_WORK);
    let mut work = limit;
    let mut read = |offset, bytes: &mut [u8]| { check()?; fetch(offset, bytes) };
    let mut input = Input { length, slice: &[], offset: 0, bytes: Vec::new(), fetch: Some(&mut read) };
    if start > head.frames || count > head.frames - start { return Err("window outside FLAC frame range"); }
    let mut pcm = Pcm::new(head, count);
    let result = decode_frames(&mut input, head, head.first_frame, start, start + count, &mut work, check, |_| Ok(()), |sample| pcm.push(sample));
    *job_work -= limit - work;
    result.map(|_| pcm.into_source(head))
}


pub(crate) struct Index {
    positions: Vec<Position>,
}

impl Index {
    pub(crate) fn build(
        head: &Layout, length: usize, work: &mut usize, check: &impl Fn() -> Result<(), &'static str>,
        mut fetch: impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>,
    ) -> Result<Self, &'static str> {
        let mut positions = Vec::with_capacity(head.index_bytes() / core::mem::size_of::<Position>());
        let mut read = |offset, bytes: &mut [u8]| { check()?; fetch(offset, bytes) };
        let mut input = Input { length, slice: &[], offset: 0, bytes: Vec::new(), fetch: Some(&mut read) };
        decode_frames(&mut input, head, head.first_frame, 0, 0, work, check, |position| {
            positions.push(position);
            Ok(())
        }, |_| {})?;
        Ok(Self { positions })
    }

    pub(crate) fn window(
        &self, head: &Layout, length: usize, id: usize, start: usize, count: usize, cache: &mut Cache, work: &mut usize,
        check: &impl Fn() -> Result<(), &'static str>,
        mut fetch: impl FnMut(usize, &mut [u8]) -> Result<(), &'static str>,
    ) -> Result<master::SourceAudio, &'static str> {
        if start > head.frames || count > head.frames - start { return Err("window outside FLAC frame range"); }
        let mut pcm = Pcm::new(head, count);
        if count == 0 { return Ok(pcm.into_source(head)); }
        let end = start + count;
        let i = self.positions.partition_point(|pos| pos.sample as usize <= start).saturating_sub(1);
        let j = self.positions.partition_point(|pos| (pos.sample as usize) < end);
        let window_end = self.positions.get(j).map_or(length, |pos| pos.offset as usize);
        let mut read = |offset, bytes: &mut [u8]| { check()?; fetch(offset, bytes) };
        let mut input = Input { length: window_end, slice: &[], offset: 0, bytes: Vec::new(), fetch: Some(&mut read) };
        let mut scratch = None;
        {
            for slot in i..j {
                check()?;
                let pos = self.positions[slot];
                let first = pos.sample as usize;
                if first >= end { break; }
                let tail = self.positions.get(slot + 1);
                let next = tail.map_or(head.frames, |p| p.sample as usize);
                let limit = tail.map_or(length, |p| p.offset as usize);
                let frame = match cache.frames.iter().position(|row| row.source == id && row.slot == slot) {
                    Some(index) => cache.frames.remove(index),
                    None => {
                        if cache.frames.len() == CACHE_FRAMES { let _ = cache.frames.remove(0); }
                        if scratch.is_none() { scratch = Some(Scratch::new(head)); }
                        let work_buf = scratch.as_mut().ok_or(BAD_DATA)?;
                        let mut bits = Bits { data: &mut input, checks: &work_buf.checks,
                            byte: pos.offset as usize, used: 0, header_crc: None, frame_crc: 0 };
                        let frame = frame_header(&mut bits, head)?;
                        if frame.number != if frame.variable { first } else { slot }
                            || frame.block != next - first { return Err("indexed FLAC frame changed"); }
                        let mut samples = Vec::with_capacity(frame.block * head.channels as usize);
                        decode_frame(&mut bits, head, &frame, &mut work_buf.left, &mut work_buf.right,
                            work, 0, frame.block, &mut |sample| samples.push(sample))?;
                        if bits.byte != limit { return Err("indexed FLAC frame extent changed"); }
                        CachedFrame { source: id, slot, samples }
                    }
                };
                let lo = start.saturating_sub(first) * head.channels as usize;
                let hi = (end.min(next) - first) * head.channels as usize;
                for sample in &frame.samples[lo..hi] { pcm.push(*sample); }
                cache.frames.push(frame);
            }
        }
        Ok(pcm.into_source(head))
    }
}


struct CachedFrame { source: usize, slot: usize, samples: Vec<i64> }


pub(crate) struct Cache { frames: Vec<CachedFrame> }

impl Cache {
    pub(crate) fn new() -> Self { Self { frames: Vec::with_capacity(CACHE_FRAMES) } }
}
