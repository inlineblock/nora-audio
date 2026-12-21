// One cache per authorized RenderSession. Source IDs index its append-only
// decoded table, never a path or an index in the trusted CLI's evicting table.
use crate::{audio, recipe, resample, timeline};

const MAX_FILTERS: usize = 2;
const MAX_WINDOWS: usize = 32;
const MAX_FRAMES: usize = 524_288; // 8 MiB stereo Q20


struct Window {
    source_id: usize,
    input_rate: u32,
    first: usize,
    count: usize,
    rate: u32,
    frames: Vec<(i64, i64)>,
}


pub(crate) struct Cache {
    filters: Vec<resample::Filter>,
    windows: Vec<Window>,
    retained: usize,
}

impl Cache {
    pub(crate) fn new() -> Self {
        Self { filters: Vec::new(), windows: Vec::new(), retained: 0 }
    }

    fn filter_index(&mut self, input: u32, output: u32) -> Result<usize, &'static str> {
        for (index, filter) in self.filters.iter().enumerate() {
            if filter.matches(input, output) { return Ok(index); }
        }
        if self.filters.len() == MAX_FILTERS { let _ = self.filters.remove(0); }
        self.filters.push(resample::prepare(input, output)?);
        Ok(self.filters.len() - 1)
    }

    pub(crate) fn render_layer(
        &mut self, mix: &mut audio::Mix, source_id: usize, source: &impl audio::SampleSource,
        layer: &recipe::Layer, plan: &timeline::Plan, reusable: bool,
        check: &impl Fn() -> Result<(), &'static str>,
    ) -> Result<(), &'static str> {
        if plan.sustain.is_some() || plan.bend.is_some() || plan.input_rate == mix.sample_rate {
            return timeline::render_layer_checked(mix, source, layer, plan, check);
        }

        // Cropping changes FIR edge clamping. Equal output lengths do not
        // make two input windows interchangeable.
        let playing = timeline::Playback { source, rate: plan.input_rate };
        let first = layer.source_in;
        let count = plan.source_count;
        let rate = mix.sample_rate;
        for play in 0..layer.plays {
            check()?;
            let placement = timeline::placement(layer, plan, play);
            if let Some(window) = self.windows.iter().find(|window| {
                window.source_id == source_id && window.first == first
                    && window.count == count && window.rate == rate
                    && window.input_rate == plan.input_rate && window.frames.len() == plan.play_frames
            }) {
                audio::layer_from_checked(mix, plan.play_frames, &placement, check, |i| window.frames[i])?;
                continue;
            }

            let index = self.filter_index(plan.input_rate, rate)?;
            let filter = &self.filters[index];
            if reusable && self.windows.len() < MAX_WINDOWS && plan.play_frames <= MAX_FRAMES - self.retained {
                let mut frames = Vec::with_capacity(plan.play_frames);
                resample::layer_prepared_checked(mix, &playing, first, count, &placement, filter, plan.play_frames, check, |frame| frames.push(frame))?;
                self.retained += frames.len();
                self.windows.push(Window { source_id, input_rate: plan.input_rate, first, count, rate, frames });
            } else {
                // A full cache or a long clip never blocks a valid render.
                resample::layer_prepared_checked(mix, &playing, first, count, &placement, filter, plan.play_frames, check, |_| {})?;
            }
        }
        Ok(())
    }
}
