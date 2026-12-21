// Integrated soft overdrive. The only mutable history is one sample plus
// its antiderivative per channel. One processor per bus; never per block.
use crate::effects::{db_to_amplitude, fadd, fdiv, fmul, fsub};


pub(crate) const MAX_DRIVE_DB: i32 = 48;
pub(crate) const MIN_TRIM_DB: i32 = -48;
pub(crate) const MAX_WET_MILLI: u32 = 1000;

#[derive(Clone, Copy)]
struct History {
    x: f64,
    root: f64,
}

pub(crate) struct Processor {
    boost: f64,
    wet: f64,
    dry: f64,
    history: [History; 2],
}

impl Processor {
    pub(crate) fn new(drive_db: f64, trim_db: f64, wet_milli: u32) -> Result<Processor, &'static str> {
        if !drive_db.is_finite() || drive_db < 0.0 || drive_db > MAX_DRIVE_DB as f64 {
            return Err("drive input boost must be 0..48 dB");
        }
        if !trim_db.is_finite() || trim_db < MIN_TRIM_DB as f64 || trim_db > 0.0 {
            return Err("drive wet output trim must be -48..0 dB");
        }
        if wet_milli > MAX_WET_MILLI { return Err("drive wet mix must be 0..1000 milli"); }
        let weight = fmul(wet_milli as f64, 0.001);
        Ok(Processor {
            boost: db_to_amplitude(drive_db),
            wet: fmul(weight, db_to_amplitude(trim_db)),
            dry: fsub(1.0, weight),
            history: [History { x: 0.0, root: 1.0 }; 2],
        })
    }

    #[inline]
    pub(crate) fn capture(&mut self, channel: usize, input: f64) -> f64 {
        if self.wet == 0.0 { return input; }
        let prev = self.history[channel];
        let x = fmul(input, self.boost);
        let root = f64::from_bits((fadd(1.0, fmul(x, x))).sqrt().to_bits());
        // Average f(x) = x / sqrt(1+x²) over the line between successive
        // samples. Rationalizing the divided difference of sqrt(1+x²)
        // avoids cancellation, including identical or nearly identical
        // inputs. This reduces foldback, not a claim of zero aliasing.
        let shaped = fdiv(fadd(x, prev.x), fadd(root, prev.root));
        self.history[channel] = History { x, root };
        fadd(fmul(input, self.dry), fmul(shaped, self.wet))
    }
}
