// Headless audio authoring for agents. File I/O is confined to the CLI and stdio MCP boundaries.


mod audio;
mod analysis;
mod sample_root;
mod sample_root_view;
mod acoustics;
mod moddelay;
mod phaser;
mod cutoff;
mod effects;
mod drive;
mod graph;
mod send;
mod routing;
mod room;
mod wave;
mod flac;
mod file_open;
mod master;
mod recipe;
mod instrument;
mod voice;
mod held_profile;
mod wavetable;
mod wavetable_source;
mod granular_phase;
mod granular_plan;
mod granular_source;
mod granular_carrier;
mod preset;
mod preflight;
mod timeline;
mod resample;
mod conversion;
mod cli;
mod mcp;
mod mcp_queue;
mod library;
mod archive;
mod pattern;
mod pattern_transform;
mod score;
mod stream;
mod stream_io;
mod render_budget;
mod sustain;
mod pitch;
mod note_amp;


fn main() {
    cli::run();
}
