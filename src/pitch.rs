// Bends contain a few musical control points, not one command per sample.
// Playback position is the integral of interpolated instantaneous rates.
use crate::audio;

const POS: usize = 1_000_000;
const FACTOR: u64 = 1 << 24;
const CLOCK: u64 = 1 << 16;
// Memory admission for authored points and prepared anchor clocks, across
// all repeated patterns in one recipe. Budget 64 bytes per point.
pub(crate) const POINT_BUDGET: usize = 16 * 1024 * 1024 / 64;
const MAX_POINTS: usize = 128;

// Nearest Q24 values for 2^(cents/1200), from -1200 through +1200 at
// 25-cent intervals. Linear interpolation between entries errs <0.05 cent.
const RATIOS: [u64; 97] = [
    8388608, 8510623, 8634413, 8760003, 8887421, 9016691, 9147842, 9280900,
    9415894, 9552851, 9691801, 9832771, 9975792, 10120894, 10268105, 10417458,
    10568984, 10722713, 10878679, 11036913, 11197448, 11360319, 11525559, 11693202,
    11863283, 12035839, 12210904, 12388516, 12568711, 12751527, 12937002, 13125175,
    13316085, 13509772, 13706276, 13905639, 14107901, 14313105, 14521294, 14732511,
    14946800, 15164206, 15384775, 15608552, 15835583, 16065917, 16299601, 16536684,
    16777216, 17021246, 17268826, 17520007, 17774841, 18033382, 18295684, 18561801,
    18831788, 19105703, 19383602, 19665543, 19951585, 20241787, 20536211, 20834917,
    21137968, 21445426, 21757357, 22073825, 22394897, 22720638, 23051117, 23386403,
    23726566, 24071677, 24421808, 24777031, 25137421, 25503054, 25874004, 26250350,
    26632170, 27019544, 27412552, 27811277, 28215802, 28626210, 29042588, 29465022,
    29893600, 30328413, 30769550, 31217103, 31671166, 32131834, 32599202, 33073369,
    33554432,
];


pub(crate) struct Curve {
    points: Vec<(usize, i16)>,
}

pub(crate) fn progress(text: &str) -> Result<usize, &'static str> {
    const ERR: &str = "bend position must be 0..100 percent with up to four decimals";
    let (integer, decimal) = text.split_once('.').unwrap_or((text, ""));
    if integer.is_empty() || integer.len() > 3 || decimal.len() > 4
        || (decimal.is_empty() && text.ends_with('.'))
        || !integer.bytes().all(|b| b.is_ascii_digit()) || !decimal.bytes().all(|b| b.is_ascii_digit()) {
        return Err(ERR);
    }
    let mut value = integer.parse::<usize>().map_err(|_| ERR)? * (POS / 100);
    let mut weight = 1000;
    for digit in decimal.bytes() {
        value += ((digit - b'0') as usize) * weight;
        weight /= 10;
    }
    if value > POS { return Err(ERR); }
    Ok(value)
}

impl Curve {
    pub(crate) fn read(text: &str) -> Result<Option<Self>, &'static str> {
        let mut points = Vec::new();
        let mut active = false;
        for pair in text.split(',') {
            if points.len() >= MAX_POINTS { return Err("too many bend control points"); }
            let (x, y) = pair.split_once(':').ok_or("bend needs PERCENT:CENTS pairs separated by commas")?;
            let x = progress(x)?;
            let y = y.parse::<i16>().ok().filter(|v| (-1200..=1200).contains(v))
                .ok_or("bend must be within -1200..1200 cents")?;
            if points.last().map_or(x != 0, |p: &(usize,i16)| p.0 >= x) {
                return Err("bend must start at 0 percent and increase in time");
            }
            points.push((x, y));
            active |= y != 0;
        }
        Ok(if active { Some(Self { points }) } else { None })
    }

    pub(crate) fn points(&self) -> usize { self.points.len() }
}

// One exact accumulated clock anchor. Time is relative to note-on. Rate and
// elapsed are both in Q16 Hz units, elapsed summed over output intervals.
#[derive(Clone, Copy)]
struct Knot { frame: usize, rate: u64, elapsed: u64 }


pub(crate) struct Clock {
    knots: Vec<Knot>,
    pub(crate) max_rate: u32,
    hold: usize,
    held_at: u64,
    held_rate: u64,
    preroll:usize,
    preroll_elapsed:u64,
}

fn target(base: u32, cents: i16) -> u64 {
    let value = (cents + 1200) as usize;
    let i = value / 25;
    let residue = value % 25;
    let lo = RATIOS[i];
    let factor = if residue == 0 { lo }
        else { lo + ((RATIOS[i + 1] - lo) * residue as u64 + 12) / 25 };
    (factor * base as u64 * CLOCK + FACTOR / 2) / FACTOR
}

// Reuse the same bounded fixed-point semitone table as recorded bends.
pub(crate) fn rate_shift(base:u32,semitones:i16)->Result<u32,&'static str>{
    if !(-12..=12).contains(&semitones) {return Err("granular pitch needs a source root within one octave");}
    let value=((target(base,semitones*100)+CLOCK/2)/CLOCK) as u32;
    if !(8000..=96000).contains(&value){return Err("granular root pitch outside sample playback rate; use a closer source");}
    Ok(value)
}

fn rate_at(a: u64, b: u64, elapsed: usize, span: usize) -> u64 {
    if b >= a { a + ((b - a) * elapsed as u64 + span as u64 / 2) / span as u64 }
    else { a - ((a - b) * elapsed as u64 + span as u64 / 2) / span as u64 }
}

// Integral of r0+(r1-r0)*x/span from 0 to t. Split the quotient first:
// delta*t <= 2^58 and remainder*t <= 2^51 within the authored timeline.
// No floating-point, 128-bit arithmetic, or history-dependent rounding.
fn area(start: u64, stop: u64, t: usize, span: usize) -> u64 {
    let t = t as u64;
    let divisor = 2 * span as u64;
    let delta = start.abs_diff(stop) * t;
    let diff = delta / divisor * t + (delta % divisor) * t / divisor;
    if stop >= start { start * t + diff } else { start * t - diff }
}

impl Clock {
    pub(crate) fn new(curve: &Curve, base: u32, duration: usize, hold: usize) -> Result<Self, &'static str> {
        let mut knots: Vec<Knot> = Vec::with_capacity(curve.points.len() + 1);
        for &(progress, cents) in &curve.points {
            let frame = ((duration as u64 * progress as u64 + POS as u64 / 2) / POS as u64) as usize;
            let rate = target(base, cents);
            if rate < 8000 * CLOCK || rate > 96000 * CLOCK {
                return Err("bent sample rate outside 8000..96000 Hz; use a closer recording");
            }
            if let Some(prev) = knots.last_mut() {
                if prev.frame == frame {
                    // Sub-sample points cannot become two audible changes.
                    prev.rate = rate;
                    continue;
                }
            }
            knots.push(Knot { frame, rate, elapsed: 0 });
        }
        let mut i = 1;
        while i < knots.len() {
            let prev = knots[i - 1];
            let mut next = knots[i];
            let span = next.frame - prev.frame;
            next.elapsed = prev.elapsed + area(prev.rate, next.rate, span, span);
            knots[i] = next;
            i += 1;
        }
        let i = knots.partition_point(|k| k.frame <= hold) - 1;
        let a = knots[i];
        let t = hold - a.frame;
        let (held_at, held_rate) = if let Some(b) = knots.get(i + 1) {
            let span = b.frame - a.frame;
            (a.elapsed + area(a.rate, b.rate, t, span), rate_at(a.rate, b.rate, t, span))
        } else {
            (a.elapsed + a.rate * t as u64, a.rate)
        };
        // Retain the authored slope unchanged up to note-off/choke. The
        // final phase and instantaneous pitch at the gate drive the tail.
        let mut max_rate = held_rate;
        // Use the whole authored peak to keep the FIR *before* a choke the
        // same as an otherwise identical note that was never choked.
        for knot in &knots { max_rate = max_rate.max(knot.rate); }
        Ok(Self { knots, hold, held_at, held_rate, max_rate: ((max_rate + CLOCK - 1) / CLOCK) as u32, preroll:0, preroll_elapsed:0 })
    }

    fn active(&self, frame: usize) -> usize {
        self.knots.partition_point(|k| k.frame <= frame) - 1
    }

    fn at(&self, frame: usize, index: usize) -> u64 {
        if frame >= self.hold { return self.held_at + self.held_rate * (frame - self.hold) as u64; }
        let a = self.knots[index];
        let t = frame - a.frame;
        if let Some(b) = self.knots.get(index + 1) {
            a.elapsed + area(a.rate, b.rate, t, b.frame - a.frame)
        } else {
            a.elapsed + a.rate * t as u64
        }
    }

    pub(crate) fn anchor_start(&mut self,source_frame:usize,output:u32)->Result<usize,&'static str>{
        let initial=self.knots[0].rate;
        let preroll=crate::resample::convert_clock_count(source_frame,initial,output as u64*CLOCK)?;
        self.preroll_elapsed=initial.checked_mul(preroll as u64).ok_or("acoustic anchor clock overflow")?;
        self.preroll=preroll;
        Ok(preroll)
    }

    fn play_at(&self, frame:usize, elapsed:usize, index:usize)->u64{
        if frame<self.preroll {self.knots[0].rate*frame as u64}
        else {self.preroll_elapsed+self.at(elapsed,index)}
    }

    pub(crate) fn sample(&self, frame: usize, output: u32) -> usize {
        let elapsed=frame.saturating_sub(self.preroll);
        (self.play_at(frame,elapsed,self.active(elapsed)) / (output as u64 * CLOCK)) as usize
    }

    pub(crate) fn phase_provider(&self, cursor: usize, output: u32) -> impl FnMut(usize) -> (i64, i64, i64) + '_ {
        let mut index = self.active(cursor.saturating_sub(self.preroll));
        let denom = output as u64 * CLOCK;
        move |frame| {
            let elapsed=frame.saturating_sub(self.preroll);
            while self.knots.get(index + 1).map_or(false, |next| next.frame <= elapsed) {
                index += 1;
            }
            let at = self.play_at(frame,elapsed,index);
            ((at / denom) as i64, (at % denom) as i64, denom as i64)
        }
    }

    // Linear-time playback has strictly positive source rate, so a finite
    // one-shot's end is located without allocating converted PCM or scanning.
    pub(crate) fn one_shot_frames(&self, available: usize, output: u32, max: usize) -> usize {
        let mut lo = 0;
        let mut hi = max;
        while lo < hi {
            let frame = lo + (hi - lo) / 2;
            if self.sample(frame, output) < available { lo = frame + 1; }
            else { hi = frame; }
        }
        lo
    }
}

pub(crate) fn work(clock: &Clock, outputs: usize, channels: u16, mix_rate: u32, builds: usize) -> usize {
    let input = clock.max_rate as usize;
    let output = mix_rate as usize;
    let radius = (18 * input.max(output) + output - 1) / output;
    let taps = 2 * radius + 1;
    taps * (outputs * channels as usize + 257 * 16 * builds) + outputs * 24
}

