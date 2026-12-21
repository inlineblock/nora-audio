// Benchmark host only. The convolver module is a portable projection of
// Nora's Rattle source, not a native Rattle executable.
mod acoustics;
mod audio;
mod effects;
use std::time::Instant;

fn read(path: &str) -> Vec<acoustics::Frame> {
    let bytes = std::fs::read(path).unwrap();
    assert!(bytes.len() % 16 == 0);
    bytes.chunks_exact(16).map(|b| (
        f64::from_le_bytes(b[0..8].try_into().unwrap()),
        f64::from_le_bytes(b[8..16].try_into().unwrap()),
    )).collect()
}
fn ms(start: Instant) -> f64 { start.elapsed().as_secs_f64()*1000.0 }

fn main() {
    let args: Vec<_> = std::env::args().collect();
    assert_eq!(args.len(), 5);
    let start = Instant::now();
    let input = read(&args[1]);
    let impulse = read(&args[2]);
    let load_ms = ms(start);
    let runs: usize = args[4].parse().unwrap();
    assert!((1..=12).contains(&runs));
    let mut metrics = Vec::new();
    let mut output = Vec::new();
    for _ in 0..runs {
        let start = Instant::now();
        let mut processor = acoustics::Convolver::new(48_000,48_000,&impulse,false,0.0,1.0).unwrap();
        let kernel_ms = ms(start);
        let allocate = Instant::now();
        let mut frames = input.clone();
        frames.resize(input.len()+processor.tail_frames(),(0.0,0.0));
        let buffer_ms = ms(allocate);
        let dsp = Instant::now();
        for block in frames.chunks_mut(5723) { processor.process(block).unwrap(); }
        let dsp_ms = ms(dsp);
        let total_ms = ms(start);
        metrics.push(format!(
            "{{\"wall_ms\":{total_ms:.6},\"ir_prepare_ms\":{kernel_ms:.6},\"allocate_input_ms\":{buffer_ms:.6},\"process_full_tail_ms\":{dsp_ms:.6}}}"
        ));
        output = frames;
    }
    let write = Instant::now();
    let mut bytes = Vec::with_capacity(16*output.len());
    for (l,r) in output { bytes.extend(l.to_le_bytes()); bytes.extend(r.to_le_bytes()); }
    std::fs::write(&args[3],bytes).unwrap();
    println!("{{\"disk_input_ms\":{load_ms:.6},\"disk_output_ms\":{:.6},\"fresh_ir\": [{}]}}",
        ms(write), metrics.join(","));
}
