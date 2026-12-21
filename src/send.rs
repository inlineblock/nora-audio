// Scaled post-rack edge: existing gain math and owned graph buffers.
use crate::{audio, effects};

type Pair = (i64, i64);


pub(crate) struct Authored {
    pub(crate) target: usize,
    pub(crate) milli: u32,
    pub(crate) points: Option<Vec<effects::GainPoint>>,
}

impl Authored {
    pub(crate) fn active(milli: u32, points: Option<&[effects::GainPoint]>) -> bool {
        milli != 0 && points.map_or(true, |p| p.iter().any(|k| k.gain_milli != 0))
    }

    // Includes authored knots, allocators, and processed scalar segments.
    pub(crate) fn storage(points: Option<&[effects::GainPoint]>) -> usize {
        128 + points.map_or(0, |curve| curve.len() * 64)
    }

    pub(crate) fn compile(&self) -> Result<Send, &'static str> {
        let curve = if let Some(points) = self.points.as_ref() {
            Some(effects::scalar_automation(points, 1000, "send curve values must be 0..1000")?)
        } else { None };
        Ok(Send { target: self.target, milli: self.milli, curve })
    }
}


pub(crate) struct Send {
    pub(crate) target: usize,
    milli: u32,
    curve: Option<effects::Automation>,
}

// Unity routes and mapped edges share the checked accumulator. Reconvergent
// paths cannot assume the old unique-tree bound.
fn route(
    output: &mut [Pair], input: &[Pair], frame: usize,
    check: &impl Fn() -> Result<(), &'static str>,
    mut apply: impl FnMut(usize, Pair) -> Result<Pair, &'static str>,
) -> Result<(), &'static str> {
    for (i, (dest, sample)) in output.iter_mut().zip(input.iter()).enumerate() {
        if i & 4095 == 0 { check()?; }
        let add = apply(frame + i, *sample)?;
        dest.0 = dest.0.checked_add(add.0).ok_or("reconvergent output exceeded mixer headroom")?;
        dest.1 = dest.1.checked_add(add.1).ok_or("reconvergent output exceeded mixer headroom")?;
    }
    Ok(())
}

pub(crate) fn primary(output: &mut [Pair], input: &[Pair],
                      check: &impl Fn() -> Result<(), &'static str>) -> Result<(), &'static str> {
    route(output, input, 0, check, |_, sample| Ok(sample))
}

fn fixed_component(value: i64, milli: i64) -> Result<i64, &'static str> {
    // Split before multiplication; signed nearest rounding is still exact.
    let r = audio::rounded_ratio((value % 1000) * milli, 1000);
    (value / 1000).checked_mul(milli).and_then(|v| v.checked_add(r))
        .ok_or("send gain exceeded mixer headroom")
}

impl Send {
    pub(crate) fn apply(&mut self, output: &mut [Pair], input: &[Pair], start: usize,
                         check: &impl Fn() -> Result<(), &'static str>) -> Result<(), &'static str> {
        if let Some(automation) = &mut self.curve {
            let cap = effects::fmul(self.milli as f64, 0.001);
            route(output, input, start, check, |frame, (left, right)| {
                let mul = effects::fmul(cap, automation.gain(frame));
                let piece = |s: i64| effects::channel_output(effects::fmul(effects::channel_input(s), mul));
                if mul == 1.0 { Ok((left, right)) }
                else if mul == 0.0 { Ok((0, 0)) }
                else { Ok((piece(left)?, piece(right)?)) }
            })
        } else if self.milli == 1000 {
            primary(output, input, check)
        } else {
            let milli = self.milli as i64;
            route(output, input, start, check, |_, (left, right)| {
                Ok((fixed_component(left,milli)?, fixed_component(right,milli)?))
            })
        }
    }
}

pub(crate) fn selftest() -> Result<(), &'static str> {
    assert!(fixed_component(i64::MAX,1000)? == i64::MAX);
    assert!(fixed_component(i64::MIN,1000)? == i64::MIN);
    assert!(fixed_component(i64::MAX,4000).is_err());
    assert!(fixed_component(-5,300)? == -2);
    assert!(primary(&mut [(i64::MAX,0)], &[(1,0)], &|| Ok(())).is_err());
    let points = Some(vec![effects::GainPoint { frame: 0, gain_milli: 0 },
        effects::GainPoint { frame: 4, gain_milli: 1000 }]);
    let authored = Authored { target: 1, milli: 1000, points };
    let pcm = [(10240, -10240); 8];
    let mut dense = [(0,0);8];
    let mut split = [(0,0);8];
    let mut a = authored.compile()?;
    let mut b = authored.compile()?;
    a.apply(&mut dense, &pcm, 0, &|| Ok(()))?;
    b.apply(&mut split[..3], &pcm[..3], 0, &|| Ok(()))?;
    b.apply(&mut split[3..], &pcm[3..], 3, &|| Ok(()))?;
    assert!(split == dense && dense[0] == (0,0) && dense[4] == pcm[4]);
    Ok(())
}
