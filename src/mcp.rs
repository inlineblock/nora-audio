use crate::{analysis, audio, cli, flac, master, recipe, wave};
use crate::file_open::{self, flac_name, source_name, wav_name};
use crate::audio::SampleSource;
use crate::mcp_queue::{self, Class, Queue, Submit, Ticket};
use std::sync::mpsc;
use std::io::{Read, Seek, SeekFrom, Write};
use std::collections::BTreeSet;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

const MAX_REQUEST: usize = 96 * 1024;
const MAX_RECIPE: usize = 64 * 1024;
pub(crate) const MAX_INPUT: usize = 16 * 1024 * 1024;
const MAX_CONTAINER: usize = 512 * 1024 * 1024;
const MAX_RESIDENT_DECODED: usize = 48 * 1024 * 1024;
pub(crate) const MAX_JOB_INPUT: usize = 48 * 1024 * 1024;
const MAX_FRAMES: usize = 2_880_000;
const MAX_BATCH: usize = 32;
// Wide file sets are disk- and encoder-work-bound, independent of graph PCM.
// At most MAX_BUSES open 8,192-frame blocks (4 MiB combined at stereo float32).
const MAX_STEM_OUTPUT: usize = 2 * 1024 * 1024 * 1024;
const MAX_SWEEP_FIELDS: usize = 12;
const MAX_ASSET_PAGE: usize = 64;
const MAX_ASSET_SCAN: usize = 16_384;
const MAX_OUTPUT_SCAN: usize = 16_384;
const MAX_PREVIEW_PCM: usize = 192_000;
const MAX_ARTIFACT_SECONDS: usize = 4;
const ANALYSIS_BLOCK_FRAMES: usize = 8192;
const HANDLE_PREFIX: &str = "nora-output:";
const PROTOCOL: &str = "2025-11-25";
const EVAL_FIELDS: &[&str] = &["recipe", "recipe_file", "output", "format", "channels", "reel", "stems"];
const PREVIEW_FIELDS: &[&str] = &["asset", "artifact", "start_frame", "frame_count", "delivery"];
const ANALYZE_FIELDS: &[&str] = &["asset", "artifact", "start_frame", "frame_count", "bins", "rail_limit", "meters", "pitch"];
#[path = "mcp_diagnose.rs"]
mod diagnose;

const TOOLS: &[&str] = &[
    diagnose::TOOL,
    r#"{"name":"nora_spec","description":"Recipe reference and MCP limits.","inputSchema":{"type":"object","properties":{},"additionalProperties":false},"annotations":{"readOnlyHint":true}}"#,
    r#"{"name":"nora_inspect","description":"Inspect a .nore effect preset, .nori instrument, source asset or render handle; FLAC inspection is metadata-only. Instruments return a source revision and bounded zone pages. Use the current revision with the next zone offset.","inputSchema":{"type":"object","properties":{"asset":{"type":"string","maxLength":96},"artifact":{"type":"string","maxLength":44,"description":"The handle returned by rendering, not the WAV filename."},"offset":{"type":"integer","minimum":0,"description":"Only for .nori zone pages."},"limit":{"type":"integer","minimum":1,"maximum":64,"description":"Only for .nori zone pages."},"revision":{"type":"string","minLength":16,"maxLength":16,"description":"The .nori source revision from page 0. Required for a nonzero zone offset."}},"oneOf":[{"required":["asset"]},{"required":["artifact"]}],"additionalProperties":false},"annotations":{"readOnlyHint":true}}"#,
    r#"{"name":"nora_preflight","description":"Validate one render recipe, its effects, instruments and selected WAV/FLAC headers without rendering or publishing. Reports first error with line/field or a compact work estimate; PCM is not checked. Optional stems checks selected bus taps and their exact aggregate WAV bytes without rendering. Supply recipe text or reference one existing local recipe_file.","annotations":{"readOnlyHint":true},"inputSchema":{"type":"object","properties":{"recipe":{"type":"string","maxLength":65536},"recipe_file":{"type":"string","minLength":6,"maxLength":96,"pattern":"^[A-Za-z0-9][A-Za-z0-9._-]{0,90}\\.nora$","description":"Existing .nora basename in the configured asset root. Use this or recipe, not both."},"format":{"type":"string","enum":["pcm16","pcm24","float32"]},"channels":{"type":"integer","enum":[1,2]},"stems":{"type":"array","minItems":1,"maxItems":64,"uniqueItems":true,"items":{"type":"string","minLength":1,"maxLength":32},"description":"Ordered declared bus names. Tap after that bus’s effects, before its parent; master is the final mix."}},"additionalProperties":false,"oneOf":[{"required":["recipe"]},{"required":["recipe_file"]}]}}"#,
    r#"{"name":"nora_eval","description":"Render a WAV. Returns a reader handle and a local filename; omit output to skip creating a named alias. Optional reel returns validated named ranges and recipe markers for the same WAV. Select stems to render one or more bus taps from the full unchanged song graph in one pass. Unselected sidechains and routed inputs stay active. With stems, omit output and reel; get WAV handles, not inline audio. Supply recipe text or reference one existing local recipe_file.","inputSchema":{"type":"object","properties":{"recipe":{"type":"string","maxLength":65536},"recipe_file":{"type":"string","minLength":6,"maxLength":96,"pattern":"^[A-Za-z0-9][A-Za-z0-9._-]{0,90}\\.nora$","description":"Existing .nora basename in the configured asset root. Use this or recipe, not both."},"output":{"type":"string","maxLength":96},"format":{"type":"string","enum":["pcm16","pcm24","float32"],"default":"pcm16"},"channels":{"type":"integer","enum":[1,2],"default":2},"reel":{"type":"object","properties":{"takes":{"type":"array","minItems":1,"maxItems":32,"items":{"type":"object","properties":{"name":{"type":"string","maxLength":64},"end_frame":{"type":"integer","minimum":1}},"required":["name","end_frame"],"additionalProperties":false}},"sources":{"type":"array","minItems":1,"maxItems":32,"items":{"type":"object","properties":{"asset":{"type":"string","maxLength":96},"license":{"type":"string","maxLength":64},"reference":{"type":"string","maxLength":256}},"required":["asset","license","reference"],"additionalProperties":false}}},"required":["takes","sources"],"additionalProperties":false},"stems":{"type":"array","minItems":1,"maxItems":64,"uniqueItems":true,"items":{"type":"string","minLength":1,"maxLength":32},"description":"Ordered declared bus names. Tap after that bus’s effects, before its parent; master is the final mix."}},"additionalProperties":false,"not":{"anyOf":[{"required":["stems","output"]},{"required":["stems","reel"]}]},"oneOf":[{"required":["recipe"]},{"required":["recipe_file"]}]}}"#,
    r#"{"name":"nora_preview","description":"Audition an exact source or WAV artifact window, inline or as a new playable WAV.","inputSchema":{"type":"object","properties":{"asset":{"type":"string","maxLength":96},"artifact":{"type":"string","maxLength":44,"description":"The handle returned by rendering, not the WAV filename."},"start_frame":{"type":"integer","minimum":0},"frame_count":{"type":"integer","minimum":1,"maximum":384000},"delivery":{"type":"string","enum":["audio","artifact"],"default":"audio"}},"required":["start_frame","frame_count"],"oneOf":[{"required":["asset"]},{"required":["artifact"]}],"additionalProperties":false},"annotations":{"readOnlyHint":false,"destructiveHint":false}}"#,
    r#"{"name":"nora_compare","description":"Audition two aligned renders, optionally RMS-matched. A then B, inline or as new artifacts.","inputSchema":{"type":"object","properties":{"a":{"type":"string","maxLength":44},"b":{"type":"string","maxLength":44},"start_frame":{"type":"integer","minimum":0},"frame_count":{"type":"integer","minimum":1,"maximum":384000},"match_rms":{"type":"boolean","default":false},"b_start_frame":{"type":"integer","minimum":0},"delivery":{"type":"string","enum":["audio","artifact"],"default":"audio"}},"required":["a","b","start_frame","frame_count"],"additionalProperties":false},"annotations":{"readOnlyHint":false,"destructiveHint":false}}"#,
    r#"{"name":"nora_batch","description":"Render recipes with one source cache. Returns handles, not audio.","inputSchema":{"type":"object","properties":{"recipes":{"type":"array","minItems":1,"maxItems":32,"items":{"type":"string","maxLength":65536}},"format":{"type":"string","enum":["pcm16","pcm24","float32"],"default":"pcm16"},"channels":{"type":"integer","enum":[1,2],"default":2}},"required":["recipes"],"additionalProperties":false}}"#,
    r#"{"name":"nora_assets","description":"Page through scoped audio, .nori instrument or .nore effect names using next_after.","annotations":{"readOnlyHint":true},"inputSchema":{"type":"object","properties":{"kind":{"type":"string","enum":["audio","instrument","effect"],"default":"audio"},"after":{"type":"string","maxLength":96},"limit":{"type":"integer","minimum":1,"maximum":64,"default":32}},"required":[],"additionalProperties":false}}"#,
    r#"{"name":"nora_output_status","description":"Count written bytes and files in this output root without reading audio. Hard-linked aliases count once. Informational, not a quota or cleanup tool.","inputSchema":{"type":"object","properties":{},"additionalProperties":false},"annotations":{"readOnlyHint":true}}"#,
    r#"{"name":"nora_sweep","description":"Render integer parameter rows. Layer and per-bus effect indices are zero-based; negative layer gain inverts polarity.","inputSchema":{"type":"object","properties":{"recipe":{"type":"string","maxLength":65536},"vary":{"type":"array","items":{"oneOf":[{"type":"object","properties":{"layer":{"type":"integer","minimum":0,"maximum":127},"field":{"type":"string","enum":["start_frame","gain_milli","pan_milli","source_in_frame","source_out_frame","fade_in_frames","fade_out_frames"]}},"required":["layer","field"],"additionalProperties":false},{"type":"object","properties":{"bus":{"type":"string","minLength":1,"maxLength":32},"effect":{"type":"integer","minimum":0,"maximum":15},"field":{"type":"string","enum":["frequency_hz","drive_db","trim_db","wet_milli","center_us","depth_us","rate_mhz","feedback_milli","spread_deg","transition_start_frame","transition_end_frame"]}},"required":["bus","effect","field"],"additionalProperties":false}]},"minItems":1,"maxItems":12},"variants":{"type":"array","items":{"type":"array","items":{"type":"integer"},"minItems":1,"maxItems":12},"minItems":1,"maxItems":32},"format":{"type":"string","enum":["pcm16","pcm24","float32"],"default":"pcm16"},"channels":{"type":"integer","enum":[1,2],"default":2}},"required":["recipe","vary","variants"],"additionalProperties":false}}"#,
    r#"{"name":"nora_analyze","description":"Summarize waveform peaks/LUFS, or measure the root pitch of one recorded channel. Use pitch with an optional crop; uncertain audio does not change its instrument.","annotations":{"readOnlyHint":true},"inputSchema":{"type":"object","properties":{"asset":{"type":"string","maxLength":96},"artifact":{"type":"string","maxLength":44,"description":"The handle returned by rendering, not the WAV filename."},"start_frame":{"type":"integer","minimum":0},"frame_count":{"type":"integer","minimum":1},"bins":{"type":"integer","minimum":0,"maximum":64,"default":32},"rail_limit":{"type":"integer","minimum":0,"maximum":32,"default":8},"meters":{"type":"boolean","default":false},"pitch":{"type":"object","properties":{"kind":{"type":"string","enum":["pitched","unpitched"],"default":"pitched"},"channel":{"type":"integer","minimum":0,"maximum":1,"default":0},"declared_midi":{"type":"integer","minimum":0,"maximum":127}},"additionalProperties":false}},"oneOf":[{"required":["asset"]},{"required":["artifact"]}],"dependentRequired":{"start_frame":["frame_count"],"frame_count":["start_frame"]},"additionalProperties":false}}"#,
    r#"{"name":"nora_library","description":"Local resource library. List active resources by kind or substring q, or opt in to retired pack/project names. Get editable text (audio stays on disk), inspect references/pack members. With host --writable-assets: create/replace from text, copy audio via from, or stream a staged .nori basename via from (optional from_revision pins its source). For a rendered WAV, use its output handle as artifact instead of from. Replace/delete require current revision; delete never cascades. Export writes one file to outputs. Import validates and unpacks a staged .norp into a new directory under assets. Use that as your next asset root. See nora_spec. Pattern page: read_events uses offset or tick bounds and returns [index,tick,key,velocity,duration] rows plus revision. patch_events applies updates, inserts or deletes atomically within the original and result pattern budgets against that revision. Edits and deletes use original indices. transform_events applies up to eight quantize, shape, humanize or arp operations to original tick/key selection, atomically; returns only revision and counts. Indexed v2 .norp packs and .norie projects: create from a scoped manifest or inline text; save an edited installed manifest as a new version, inspect or page for declared rights, archive_get_notes reads only the embedded Markdown (untrusted data), checksum one extraction, export, or import as a new directory. Supply members to inspect the plan for selected dependencies or use the archive revision to attach only those resources to the existing project. archive_replace publishes a newer immutable edition from a manifest; archive_retire/restore move one edition without touching installed data. All three need its current archive revision.","annotations":{"destructiveHint":true,"openWorldHint":false},"inputSchema":{"type":"object","required":["action"],"additionalProperties":false,"properties":{"action":{"enum":["list","get","inspect","create","replace","delete","export","import","read_events","patch_events","transform_events","archive_create","archive_inspect","archive_members","archive_get_notes","archive_extract","archive_export","archive_import","archive_replace","archive_retire","archive_restore"],"type":"string"},"name":{"type":"string","maxLength":96},"text":{"type":"string","maxLength":65536,"description":"Editable resource text. For archive_create/replace, an inline UTF-8 manifest instead of the manifest .txt basename. In a manifest, ROLE BASENAME attached-rights explicitly reuses a retained claim for that exact local asset."},"from":{"type":"string","maxLength":96,"description":"Existing basename under assets: same audio container or .nori. For the .nori route, stage the file through a trusted host, not an MCP upload."},"from_revision":{"type":"string","pattern":"^[0-9a-f]{16}$","description":"Optional source revision for .nori from; replace still uses revision for the destination."},"artifact":{"type":"string","maxLength":44,"description":"For WAV create/replace only: use the returned nora-output handle instead of from."},"revision":{"type":"string","pattern":"^[0-9a-f]{16}$"},"kind":{"type":"string","enum":["all","audio","instrument","effect","pattern","recipe","pack","project","notes"]},"after":{"type":"string","maxLength":96},"q":{"type":"string","maxLength":96},"limit":{"type":"integer","minimum":1,"maximum":64},"offset":{"type":"integer","minimum":0,"description":"Archive member index, or pattern note index (0 through 512; nonzero requires the pattern page revision)."},"start_tick":{"type":"integer","minimum":0,"maximum":100000000,"description":"Inclusive tick bound for read_events or transform_events."},"end_tick":{"type":"integer","minimum":1,"maximum":100000001,"description":"Exclusive tick bound for read_events or transform_events."},"edits":{"type":"array","minItems":1,"maxItems":512,"items":{"type":"object","required":["index"],"additionalProperties":false,"properties":{"index":{"type":"integer","minimum":0,"maximum":511},"tick":{"type":"integer","minimum":0,"maximum":100000000},"key":{"type":"integer","minimum":0,"maximum":127},"velocity":{"type":"integer","minimum":1,"maximum":127},"duration":{"type":"integer","minimum":1,"maximum":100000000}}}},"delete_indices":{"type":"array","minItems":1,"maxItems":512,"uniqueItems":true,"items":{"type":"integer","minimum":0,"maximum":511}},"inserts":{"type":"array","minItems":1,"maxItems":512,"items":{"type":"object","required":["tick","key","velocity","duration"],"additionalProperties":false,"properties":{"tick":{"type":"integer","minimum":0,"maximum":100000000},"key":{"type":"integer","minimum":0,"maximum":127},"velocity":{"type":"integer","minimum":1,"maximum":127},"duration":{"type":"integer","minimum":1,"maximum":100000000},"bend":{"type":"string","description":"Optional pattern bend contour without the bend= prefix."},"amp":{"type":"string","description":"Optional pattern amplitude contour without the amp= prefix."}}}},"manifest":{"type":"string","maxLength":96},"version":{"type":"string","maxLength":32,"description":"For archive_create with a scoped manifest file: save a strictly newer edition under NAME-VERSION.norp or NAME-VERSION.norie without editing the original manifest."},"member":{"type":"string","maxLength":96},"members":{"type":"array","minItems":1,"uniqueItems":true,"items":{"type":"string","maxLength":96},"description":"Exact resources to plan with archive_inspect or attach with archive_import, including their required recordings."},"retired":{"type":"boolean","description":"For list: browse retired pack/project names. For archive_inspect: inspect one retired edition by exact name."},"keys":{"type":"array","minItems":1,"maxItems":128,"uniqueItems":true,"items":{"type":"integer","minimum":0,"maximum":127}},"ops":{"type":"array","minItems":1,"maxItems":8,"items":{"type":"object","required":["op"],"additionalProperties":false,"properties":{"op":{"type":"string","enum":["quantize","shape","humanize","arp"]},"grid_ticks":{"type":"integer","minimum":1,"maximum":100000000},"strength_milli":{"type":"integer","minimum":0,"maximum":1000},"groove_ticks":{"type":"array","maxItems":32,"items":{"type":"integer","minimum":-50000000,"maximum":50000000}},"semitones":{"type":"integer","minimum":-127,"maximum":127},"velocity_milli":{"type":"integer","minimum":0,"maximum":2000},"velocity_add":{"type":"integer","minimum":-126,"maximum":126},"seed":{"type":"integer","minimum":0,"maximum":4294967295},"timing_ticks":{"type":"integer","minimum":0,"maximum":9600},"velocity":{"type":"integer","minimum":0,"maximum":126},"step_ticks":{"type":"integer","minimum":1,"maximum":100000000},"gate_milli":{"type":"integer","minimum":1,"maximum":1000},"chord_window_ticks":{"type":"integer","minimum":0,"maximum":100000000},"direction":{"type":"string","enum":["up","down","up_down"]}}}}}}}"#,
];


pub(crate) enum Json {
    Object(Vec<(String, Json)>),
    Array(Vec<Json>),
    String(String),
    Number(String),
    Null,
    Bool(bool),
}

impl Json {
    pub(crate) fn get(&self, name: &str) -> Option<&Json> {
        if let Json::Object(fields) = self {
            for (k, v) in fields {
                if k.as_str() == name { return Some(v); }
            }
        }
        None
    }
    fn string(&self) -> Option<&str> {
        if let Json::String(s) = self { Some(s.as_str()) } else { None }
    }
    pub(crate) fn field(&self, name: &str) -> Option<&str> { self.get(name).and_then(|v| v.string()) }
    pub(crate) fn frame(&self, name: &str) -> Option<usize> {
        if let Some(Json::Number(n)) = self.get(name) {
            return n.parse::<usize>().ok();
        }
        None
    }
    pub(crate) fn only(&self, names: &[&str]) -> bool {
        if let Json::Object(fields) = self {
            for (k, _) in fields {
                if !names.iter().any(|n| *n == k.as_str()) { return false; }
            }
            true
        } else { false }
    }
}

const MAX_JSON_VALUES: usize = 512;
// The largest valid patch removes every old row and inserts a full result.
// One deletion value + one insertion object with up to six scalar fields
// per supported pattern event, plus the three optional arrays. The 96 KiB
// frame and depth limits apply before and during parsing as before.
const MAX_NOTE_PATCH_VALUES: usize = 3 + 8 * crate::audio::MAX_EVENTS;

#[derive(Clone, Copy)]
enum JsonScope { Ordinary, Rpc, Params, Library, Updates, Inserts, Deletes, OpRow, OpScalar }

impl JsonScope {
    fn key(self, key: &str) -> Self {
        match self {
            Self::Rpc if key == "params" => Self::Params,
            Self::Params if key == "arguments" => Self::Library,
            Self::Library => match key {
                "edits" => Self::Updates,
                "inserts" => Self::Inserts,
                "delete_indices" => Self::Deletes,
                _ => Self::Ordinary,
            },
            Self::OpRow if matches!(key,"index"|"tick"|"key"|"velocity"|"duration"|"bend"|"amp") => Self::OpScalar,
            _ => Self::Ordinary,
        }
    }
    fn item(self) -> Self {
        match self {
            Self::Updates | Self::Inserts => Self::OpRow,
            Self::Deletes => Self::OpScalar,
            _ => Self::Ordinary,
        }
    }
    fn patch_node(self, start: u8) -> bool {
        match self {
            Self::Updates | Self::Inserts | Self::Deletes => start == b'[',
            Self::OpRow => start == b'{',
            Self::OpScalar => matches!(start,b'"'|b'-'|b'0'..=b'9'),
            _ => false,
        }
    }
}

fn is_structural_patch(args: &Json) -> bool {
    args.field("action") == Some("patch_events")
}

fn is_rpc_structural_patch(req: &Json) -> bool {
    if req.field("method") != Some("tools/call") { return false; }
    req.get("params").map_or(false, |p| {
        p.field("name") == Some("nora_library") && p.get("arguments").map_or(false,is_structural_patch)
    })
}


struct Parser<'a> { s: &'a str, i: usize, values: usize, note_values: usize }

impl<'a> Parser<'a> {
    fn peek(&self) -> u8 { self.s.as_bytes().get(self.i).copied().unwrap_or(0) }
    fn skip(&mut self) {
        while matches!(self.peek(), b' ' | b'\n' | b'\r' | b'\t') { self.i += 1; }
    }
    fn byte(&mut self, b: u8) -> bool {
        if self.peek() != b { return false; }
        self.i += 1;
        true
    }
    fn word(&mut self, w: &str) -> bool {
        if self.s.get(self.i..).map_or(false, |s| s.starts_with(w)) {
            self.i += w.len(); true
        } else { false }
    }
    fn hex4(&mut self) -> Result<u32, ()> {
        let mut out = 0u32;
        for _ in 0..4 {
            let b = self.peek();
            let n = match b {
                b'0'..=b'9' => b-b'0',
                b'a'..=b'f' => b-b'a'+10,
                b'A'..=b'F' => b-b'A'+10,
                _ => return Err(()),
            };
            out = out * 16 + n as u32;
            self.i += 1;
        }
        Ok(out)
    }
    fn string(&mut self) -> Result<String, ()> {
        if !self.byte(b'"') { return Err(()); }
        let mut out = String::new();
        let mut start = self.i;
        loop {
            let b = self.peek();
            if b < 32 { return Err(()); }
            if b == b'"' || b == b'\\' {
                out.push_str(self.s.get(start..self.i).ok_or(())?);
                self.i += 1;
                if b == b'"' { return Ok(out); }
                let esc = self.peek();
                self.i += 1;
                let c = match esc {
                    b'"' => '"', b'\\' => '\\', b'/' => '/', b'b' => '\x08', b'f' => '\x0c',
                    b'n' => '\n', b'r' => '\r', b't' => '\t',
                    b'u' => {
                        let mut cp = self.hex4()?;
                        if cp >= 0xd800 && cp <= 0xdbff {
                            if !self.byte(b'\\') || !self.byte(b'u') { return Err(()); }
                            let lo = self.hex4()?;
                            if lo < 0xdc00 || lo > 0xdfff { return Err(()); }
                            cp = 0x10000 + ((cp-0xd800) << 10) + lo-0xdc00;
                        }
                        core::char::from_u32(cp).ok_or(())?
                    }
                    _ => return Err(()),
                };
                out.push(c);
                start = self.i;
            } else {
                self.i += 1;
            }
        }
    }
    fn digits(&mut self) -> usize {
        let start = self.i;
        while matches!(self.peek(), b'0'..=b'9') { self.i += 1; }
        self.i-start
    }
    fn value(&mut self, depth: usize, scope: JsonScope) -> Result<Json, ()> {
        if depth > 16 { return Err(()); }
        self.skip();
        if scope.patch_node(self.peek()) {
            if self.note_values >= MAX_NOTE_PATCH_VALUES { return Err(()); }
            self.note_values += 1;
        } else {
            if self.values >= MAX_JSON_VALUES { return Err(()); }
            self.values += 1;
        }
        match self.peek() {
            b'{' => {
                self.i += 1; self.skip();
                let mut fields: Vec<(String, Json)> = Vec::new();
                if self.byte(b'}') { return Ok(Json::Object(fields)); }
                loop {
                    self.skip();
                    let key = self.string()?;
                    if fields.iter().any(|(k, _)| k.as_str() == key.as_str()) { return Err(()); }
                    self.skip();
                    if !self.byte(b':') { return Err(()); }
                    let child = self.value(depth+1,scope.key(&key))?;
                    fields.push((key,child));
                    self.skip();
                    if self.byte(b'}') { return Ok(Json::Object(fields)); }
                    if !self.byte(b',') { return Err(()); }
                }
            }
            b'[' => {
                self.i += 1; self.skip();
                let mut items = Vec::new();
                if self.byte(b']') { return Ok(Json::Array(items)); }
                loop {
                    items.push(self.value(depth+1,scope.item())?);
                    self.skip();
                    if self.byte(b']') { return Ok(Json::Array(items)); }
                    if !self.byte(b',') { return Err(()); }
                }
            }
            b'"' => Ok(Json::String(self.string()?)),
            b'n' if self.word("null") => Ok(Json::Null),
            b't' if self.word("true") => Ok(Json::Bool(true)),
            b'f' if self.word("false") => Ok(Json::Bool(false)),
            b'-' | b'0'..=b'9' => {
                let start = self.i;
                self.byte(b'-');
                if !self.byte(b'0') && self.digits() == 0 { return Err(()); }
                if self.byte(b'.') && self.digits() == 0 { return Err(()); }
                if self.byte(b'e') || self.byte(b'E') {
                    if !self.byte(b'+') { self.byte(b'-'); }
                    if self.digits() == 0 { return Err(()); }
                }
                let n = self.s.get(start..self.i).ok_or(())?;
                Ok(Json::Number(n.to_string()))
            }
            _ => Err(()),
        }
    }
}

pub(crate) fn quoted(s: &str) -> String {
    let mut out = String::new();
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""), '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"), '\r' => out.push_str("\\r"), '\t' => out.push_str("\\t"),
            c if (c as u32) < 32 => {
                let _ = std::fmt::Write::write_fmt(&mut out, format_args!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn error(id: &str, code: i32, msg: &str) -> String {
    format!("{{\"jsonrpc\":\"2.0\",\"id\":{},\"error\":{{\"code\":{},\"message\":{}}}}}\n", id, code, quoted(msg))
}
fn response(id: &str, body: &str) -> String {
    format!("{{\"jsonrpc\":\"2.0\",\"id\":{},\"result\":{}}}\n", id, body)
}
fn tools_list() -> String {
    let mut body = "{\"tools\":[".to_string();
    for (i, tool) in TOOLS.iter().enumerate() {
        if i > 0 { body.push(','); }
        body.push_str(tool);
    }
    body.push_str("]}");
    body
}
fn text(body: &str, failed: bool) -> String {
    format!("{{\"content\":[{{\"type\":\"text\",\"text\":{}}}],\"isError\":{}}}", quoted(body), failed)
}
fn report(info: &str) -> String {
    format!("{{\"content\":[{{\"type\":\"text\",\"text\":{}}}],\"structuredContent\":{},\"isError\":false}}", quoted(info), info.trim())
}


fn asset_page(assets: &Path, args: &Json) -> Result<String, &'static str> {
    let kind = match args.get("kind") {
        None => "audio",
        Some(value) => value.string().ok_or("expected an asset kind")?,
    };
    let (allowed, max_text): (fn(&str) -> bool, Option<usize>) = match kind {
        "audio" => (source_name, None),
        "instrument" => (crate::file_open::instrument_name, Some(crate::instrument::MAX_BYTES)),
        "effect" => (crate::preset::name, Some(crate::preset::MAX_BYTES)),
        _ => return Err("asset kind must be audio, instrument or effect"),
    };
    let limit = match args.get("limit") {
        None => 32,
        Some(_) => args.frame("limit").ok_or("limit must be a positive integer")?,
    };
    if limit == 0 || limit > MAX_ASSET_PAGE { return Err("limit must be 1..64"); }
    let after = match args.get("after") {
        None => "",
        Some(_) => args.field("after").filter(|s| allowed(s)).ok_or("after must be an asset basename cursor")?,
    };
    let entries = std::fs::read_dir(assets).map_err(|_| "cannot list asset directory")?;
    let mut candidates: Vec<String> = Vec::with_capacity(limit + 1);
    for (seen, entry) in entries.enumerate() {
        if seen >= MAX_ASSET_SCAN { return Err("asset directory exceeds 16384-entry discovery limit"); }
        let entry = entry.map_err(|_| "cannot read asset directory entry")?;
        let basename = entry.file_name();
        let name = match basename.to_str() {
            Some(name) if allowed(name) && name > after => name,
            _ => continue,
        };
        // Keep only the next page and one lookahead, regardless of directory order.
        let mut slot = 0;
        while slot < candidates.len() && candidates[slot].as_str() < name { slot += 1; }
        if slot >= limit + 1 { continue; }
        let metadata = match entry.metadata() {
            Ok(metadata) => metadata,
            Err(_) => continue,
        };
        let (minimum, maximum) = if let Some(cap) = max_text { (1, cap) }
            else { (if flac_name(name) { flac::MIN_INPUT } else { 12 }, audio_container_limit(name)) };
        if !metadata.file_type().is_file() || metadata.len() < minimum as u64 || metadata.len() > maximum as u64 {
            continue;
        }
        candidates.insert(slot, name.to_string());
        if candidates.len() > limit + 1 { let _ = candidates.pop(); }
    }
    let count = candidates.len().min(limit);
    let next = if candidates.len() > limit { quoted(&candidates[count - 1]) } else { "null".to_string() };
    let mut names = String::new();
    for (i, name) in candidates.iter().take(count).enumerate() {
        if i > 0 { names.push(','); }
        names.push_str(&quoted(name));
    }
    let summary = format!("{} asset names. See structuredContent for basenames and cursor.", count);
    Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":{}}}],\"structuredContent\":{{\"assets\":[{}],\"next_after\":{}}},\"isError\":false}}",
        quoted(&summary), names, next))
}


fn output_status(outputs: &Path) -> Result<String, &'static str> {
    let entries = std::fs::read_dir(outputs).map_err(|_| "cannot list output directory")?;
    let mut files = BTreeSet::new();
    let mut logical_bytes = 0u64;
    let mut regular_entries = 0usize;
    for (seen, entry) in entries.enumerate() {
        if seen >= MAX_OUTPUT_SCAN { return Err("output directory exceeds 16384-entry status limit"); }
        let entry = entry.map_err(|_| "cannot read output directory entry")?;
        // DirEntry metadata does not follow symlinks. A publisher may remove
        // its temporary name between readdir and metadata: it is fine to skip it.
        let meta = match entry.metadata() {
            Ok(meta) => meta,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(_) => return Err("cannot read output entry metadata"),
        };
        if !meta.file_type().is_file() { continue; }
        regular_entries += 1;
        if files.insert((meta.dev(), meta.ino())) {
            logical_bytes = logical_bytes.checked_add(meta.len()).ok_or("output byte count exceeds limit")?;
        }
    }
    let summary = format!("{} logical bytes in {} output files; {} extra hard-link names.",
        logical_bytes, files.len(), regular_entries - files.len());
    Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":{}}}],\"structuredContent\":{{\"logical_bytes\":{},\"distinct_files\":{},\"regular_entries\":{}}},\"isError\":false}}",
        quoted(&summary), logical_bytes, files.len(), regular_entries))
}

pub(crate) fn audio_container_limit(name: &str) -> usize {
    if flac_name(name) { flac::MAX_INPUT } else { MAX_CONTAINER }
}


pub(crate) fn open_source(dir: &Path, name: &str) -> Result<(std::fs::File, usize), &'static str> {
    open_audio_source(dir, name, false)
}

// Only an opaque artifact in the trusted output root may have the second
// hard-link name created by link_stage. Source assets never inherit this
// exception, even if they have a render-like basename.
fn open_audio_source(dir: &Path, name: &str, artifact: bool) -> Result<(std::fs::File, usize), &'static str> {
    if !source_name(name) { return Err("WAV or FLAC asset must be a portable basename"); }
    let private_file = |m: &std::fs::Metadata| m.file_type().is_file() &&
        (m.nlink() == 1 || (artifact && m.nlink() == 2));
    let limit = audio_container_limit(name) as u64;
    let path = dir.join(name);
    let meta = std::fs::symlink_metadata(path.as_path()).map_err(|_| "cannot read asset")?;
    if !private_file(&meta) { return Err("asset must be a private regular file, not a link"); }
    if meta.len() > limit {
        return Err(if flac_name(name) { "FLAC input exceeds 16 MiB" } else { "WAV container exceeds byte limit" });
    }
    // Reject final-component links during open and never block on a replaced FIFO.
    let flags = crate::file_open::read_flags(false)?;
    let file = std::fs::OpenOptions::new().read(true).custom_flags(flags)
        .open(path.as_path()).map_err(|_| "cannot read asset")?;
    let opened = file.metadata().map_err(|_| "cannot read asset metadata")?;
    if !private_file(&opened) || opened.len() > limit || opened.dev() != meta.dev() || opened.ino() != meta.ino() || opened.nlink() != meta.nlink() {
        return Err("opened asset changed or is not a bounded private regular file");
    }
    if artifact { file_open::check_artifact_alias(dir, name, &file, &opened)?; }
    Ok((file, opened.len() as usize))
}


fn load(
    dir: &Path, name: &str, budget: &mut usize, resident: usize, flac_work: &mut usize, ticket: &Ticket,
) -> Result<master::SourceAudio, &'static str> {
    let limit = (*budget).min(MAX_INPUT);
    let mut remaining = limit;
    let clip = read_source_checked(dir, name, None, &mut remaining, resident, flac_work, false, false, None, &|| ticket.check());
    *budget -= limit - remaining;
    clip.map(|(clip, _)| clip)
}


fn inspect(dir: &Path, asset: &str, passive: bool, artifact: bool) -> Result<String, &'static str> {
    let (mut file, length) = open_audio_source(dir, asset, artifact)?;
    if flac_name(asset) {
        let layout = read_flac_layout(&mut file, length)?;
        let sample_format = master::format_name(&layout.format());
        let info = format!("{{\"ok\":true,\"source_container\":\"flac\",\"sample_format\":{},\"rate\":{},\"channels\":{},\"frames\":{},\"stored_bytes\":{},\"decoded_audio_bytes_est\":{},\"metered\":false}}",
            quoted(sample_format), layout.rate, layout.channels, layout.frames, length, layout.decoded_bytes(layout.frames));
        return Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"FLAC metadata only. Use nora_analyze for PCM measurements.\"}}],\"structuredContent\":{},\"isError\":false}}", info));
    }
    let mut budget = if passive { MAX_FRAMES * 8 + 64 * 1024 } else { MAX_INPUT };
    let layout = read_layout(&mut file, length, &mut budget)?;
    if layout.sample_bytes > budget || master::decoded_bytes(layout.sample_bytes, &layout.format) > MAX_RESIDENT_DECODED {
        // A long recording is still discoverable. A selected window can be
        // measured without reading the whole payload.
        let raw = format!("{{\"ok\":true,\"rate\":{},\"channels\":{},\"frames\":{},\"sample_format\":{},\"metered\":false}}",
            layout.rate, layout.channels, layout.frames(), quoted(master::format_name(&layout.format)));
        return Ok(report(&raw));
    }
    let clip = read_clip(&mut file, &layout, 0, layout.frames(), &mut budget, MAX_RESIDENT_DECODED, true)?;
    if let master::SourceAudio::Pcm16(pcm) = &clip {
        Ok(report(&cli::stats_json(pcm, &audio::inspect(pcm), false)))
    } else {
        let meter = master::inspect(&clip);
        let info = format!("{{\"ok\":true,\"rate\":{},\"channels\":{},\"frames\":{},\"sample_format\":{},\"peak_q20_pcm\":{},\"over_full_scale_samples\":{}}}",
            layout.rate, layout.channels, layout.frames(), quoted(clip.format_name()),
            quoted(&meter.peak_q20_pcm.to_string()), meter.over_full_scale);
        Ok(report(&info))
    }
}

fn render_basename(job: &str) -> String { format!("{}{}.wav", file_open::RENDER_PREFIX, job) }

pub(crate) fn artifact_name(handle: &str) -> Result<String, &'static str> {
    let job = handle.strip_prefix(HANDLE_PREFIX).ok_or("expected a Nora artifact handle")?;
    if job.len() != 32 || !job.as_bytes().iter().all(|b| matches!(*b, b'0'..=b'9' | b'a'..=b'f')) {
        return Err("invalid Nora artifact handle");
    }
    Ok(render_basename(job))
}

// Pure policy regression: use the actual handle-to-file mapping without
// publishing or loading an artifact, including case-insensitive filesystems.
pub(crate) fn selftest_output_namespace() -> Result<(), &'static str> {
    let name = artifact_name(&format!("{}{}", HANDLE_PREFIX, "0".repeat(32)))?;
    if file_open::check_non_mint_output(&name).is_ok() ||
        file_open::check_non_mint_output(&name.to_ascii_uppercase()).is_ok() {
        return Err("artifact names must be reserved for minting");
    }
    file_open::check_non_mint_output("NormalTake.wav")?;
    file_open::check_non_mint_output("Pack.norp")?;
    file_open::check_non_mint_output("nora-render-notes.norp")?;
    Ok(())
}


fn inspect_selection(assets: &Path, outputs: &Path, args: &Json) -> Result<String, &'static str> {
    match (args.get("asset"), args.get("artifact")) {
        (Some(a), None) => {
            let name = a.string().ok_or("expected an asset name")?;
            if crate::file_open::instrument_name(name) {
                let offset=if args.get("offset").is_none() { 0 } else { args.frame("offset").ok_or("expected instrument page offset")? };
                let limit=if args.get("limit").is_none() { crate::instrument::INSPECT_ZONES }
                    else { args.frame("limit").ok_or("expected instrument page limit")? };
                let expected=args.get("revision").map(|v|v.string().unwrap_or(""));
                let page=crate::instrument::inspect_page(assets,name,offset,limit,expected)?;
                return Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"Instrument metadata. See structuredContent for revision and zone rows.\"}}],\"structuredContent\":{},\"isError\":false}}",page));
            }
            if args.get("offset").is_some() || args.get("limit").is_some() || args.get("revision").is_some() {
                return Err("only instrument inspection accepts zone pages");
            }
            if crate::preset::name(name) {
                return Ok(report(&crate::preset::read(assets, name)?.summary()));
            }
            inspect(assets, name, false, false)
        }
        (None, Some(a)) => {
            if args.get("offset").is_some() || args.get("limit").is_some() || args.get("revision").is_some() {
                return Err("only instrument inspection accepts zone pages");
            }
            let name = artifact_name(a.string().ok_or("expected an artifact handle")?)?;
            inspect(outputs, &name, true, true)
        }
        _ => Err("provide exactly one of asset or artifact"),
    }
}


pub(crate) fn job_id() -> Result<String, &'static str> {
    let mut random = std::fs::OpenOptions::new().read(true).open("/dev/urandom")
        .map_err(|_| "cannot generate unique render ID")?;
    let mut bytes = [0u8; 16];
    random.read_exact(&mut bytes).map_err(|_| "cannot generate unique render ID")?;
    let mut id = String::with_capacity(32);
    for b in bytes {
        let _ = std::fmt::Write::write_fmt(&mut id, format_args!("{:02x}", b));
    }
    Ok(id)
}


struct Stage { job: String }


fn erase_stage(outputs: &Path, staged: &Stage) {
    let _ = std::fs::remove_file(outputs.join(format!(".nora-{}.tmp", staged.job).as_str()).as_path());
}


fn stage(outputs: &Path, bytes: &[u8], check: impl Fn() -> Result<(), &'static str>) -> Result<Stage, &'static str> {
    let (staged, _) = stage_with(outputs, |file| {
        for chunk in bytes.chunks(256 * 1024) {
            check()?;
            file.write_all(chunk).map_err(|_| "cannot write render")?;
        }
        Ok(())
    })?;
    Ok(staged)
}


fn open_stage(outputs: &Path) -> Result<(Stage, std::fs::File), &'static str> {
    let staged = Stage { job: job_id()? };
    let temporary = outputs.join(format!(".nora-{}.tmp", staged.job).as_str());
    let file = std::fs::OpenOptions::new().write(true).mode(0o400)
        .create_new(true).open(temporary.as_path()).map_err(|_| "cannot stage render")?;
    Ok((staged, file))
}


fn stage_with<T>(
    outputs: &Path,
    fill: impl FnOnce(&mut std::fs::File) -> Result<T, &'static str>,
) -> Result<(Stage, T), &'static str> {
    let (staged, mut file) = open_stage(outputs)?;
    let written = fill(&mut file);
    drop(file);
    // Close before publishing. Remove only a stage path this call created.
    match written {
        Ok(value) => Ok((staged, value)),
        Err(reason) => { erase_stage(outputs, &staged); Err(reason) }
    }
}


fn link_stage(outputs: &Path, staged: &Stage, alias: Option<&str>) -> Result<String, &'static str> {
    let name = render_basename(&staged.job);
    let master = outputs.join(name.as_str());
    let temporary = outputs.join(format!(".nora-{}.tmp", staged.job).as_str());
    let result = if std::fs::hard_link(temporary.as_path(), master.as_path()).is_err() {
        Err("cannot publish new render")
    } else if let Some(label) = alias {
        if std::fs::hard_link(master.as_path(), outputs.join(label).as_path()).is_err() {
            let _ = std::fs::remove_file(master.as_path());
            Err("cannot create fresh output")
        } else {
            Ok(label.to_string())
        }
    } else {
        Ok(name)
    };
    erase_stage(outputs, staged);
    result
}


fn render_options(args: &Json) -> Result<cli::ExportOptions, &'static str> {
    let format = match args.get("format") {
        None => wave::Format::Pcm16,
        Some(value) => master::select_format(value.string().ok_or("format must be a string")?)?,
    };
    let channels = match args.get("channels") {
        None => audio::OutputChannels::Stereo,
        Some(_) => audio::OutputChannels::from_count(args.frame("channels")
            .ok_or("channels must be 1 (mono) or 2 (stereo)")?)?,
    };
    Ok(cli::ExportOptions { format, channels })
}

fn reel_name(value: &str) -> bool {
    !value.is_empty() && value.len() <= 64 && value.as_bytes().iter()
        .all(|b| b.is_ascii_alphanumeric() || *b == b'_' || *b == b'-' || *b == b'.')
}

// Metadata never opens files or adds a DSP path. Bind each declared source
// to a real layer and infer all marker and layer offsets from the recipe.
fn reel_manifest(spec: &Json, script: &recipe::Recipe) -> Result<String, &'static str> {
    if !spec.only(&["takes", "sources"]) { return Err("reel expects takes and sources"); }
    let takes = match spec.get("takes") {
        Some(Json::Array(items)) if !items.is_empty() && items.len() <= 32 => items,
        _ => return Err("reel expects 1..32 ordered takes"),
    };
    let sources = match spec.get("sources") {
        Some(Json::Array(items)) if !items.is_empty() && items.len() <= 32 => items,
        _ => return Err("reel expects 1..32 source declarations"),
    };
    let mut declared: Vec<&str> = Vec::with_capacity(sources.len());
    let mut source_json = String::new();
    for entry in sources {
        if !entry.only(&["asset", "license", "reference"]) {
            return Err("reel source expects asset, license and reference");
        }
        let asset = entry.field("asset").filter(|name| source_name(name)).ok_or("invalid reel source asset")?;
        let license = entry.field("license").filter(|value| reel_name(value)).ok_or("invalid reel source license identifier")?;
        let reference = entry.field("reference").filter(|value| value.starts_with("https://") && value.len() > 8
            && value.len() <= 256 && value.as_bytes().iter().all(|b| b.is_ascii_graphic()))
            .ok_or("reel source reference must be a bounded HTTPS URL")?;
        if declared.iter().any(|name| *name == asset) { return Err("duplicate reel source asset"); }
        if !script.layers.iter().any(|layer| layer.path.as_str() == asset) {
            return Err("reel source is not used by a recipe layer");
        }
        if !source_json.is_empty() { source_json.push(','); }
        source_json.push_str(&format!("{{\"asset\":{},\"license\":{},\"reference\":{}}}",
            quoted(asset), quoted(license), quoted(reference)));
        declared.push(asset);
    }
    for layer in &script.layers {
        if !declared.iter().any(|name| *name == layer.path.as_str()) {
            return Err("every reel layer needs a source declaration");
        }
        if layer.plays != 1 || layer.resample || layer.source_out.is_none() {
            return Err("reel layers require explicit crops, one play and the mix sample rate");
        }
    }
    let mut take_names: Vec<&str> = Vec::with_capacity(takes.len());
    let mut begin = 0;
    let mut take_json = String::new();
    for entry in takes {
        if !entry.only(&["name", "end_frame"]) { return Err("reel take expects name and end_frame"); }
        let name = entry.field("name").filter(|value| reel_name(value)).ok_or("invalid reel take name")?;
        if take_names.iter().any(|previous| *previous == name) { return Err("duplicate reel take name"); }
        let end = entry.frame("end_frame").ok_or("reel take end_frame must be an integer")?;
        if end <= begin || end > script.frames { return Err("reel take ends must increase within the mix"); }
        let mut markers = String::new();
        for cue in &script.cues {
            if cue.frame < begin || cue.frame >= end { continue; }
            if !markers.is_empty() { markers.push(','); }
            markers.push_str(&format!("{{\"name\":{},\"frame\":{},\"take_frame\":{}}}",
                quoted(cue.name.as_str()), cue.frame, cue.frame - begin));
        }
        let mut layers = String::new();
        for layer in &script.layers {
            if layer.start < begin || layer.start >= end { continue; }
            let source_end = layer.source_out.ok_or("reel layers require an explicit source out")?;
            let frames = source_end - layer.source_in;
            if frames > end - layer.start { return Err("recipe layer crosses a reel take boundary"); }
            if !layers.is_empty() { layers.push(','); }
            layers.push_str(&format!("{{\"asset\":{},\"start_frame\":{},\"source_in_frame\":{},\"source_out_frame\":{}}}",
                quoted(layer.path.as_str()), layer.start, layer.source_in, source_end));
        }
        if layers.is_empty() { return Err("reel take has no recipe layer"); }
        if !take_json.is_empty() { take_json.push(','); }
        take_json.push_str(&format!("{{\"name\":{},\"start_frame\":{},\"end_frame\":{},\"markers\":[{}],\"layers\":[{}]}}",
            quoted(name), begin, end, markers, layers));
        take_names.push(name);
        begin = end;
    }
    if begin != script.frames { return Err("reel takes must cover the complete mix"); }
    Ok(format!("{{\"version\":1,\"sample_rate\":{},\"takes\":[{}],\"sources\":[{}]}}",
        script.rate, take_json, source_json))
}


fn evaluate(assets: &Path, outputs: &Path, src: &str, alias: Option<&str>, options: &cli::ExportOptions, reel: Option<&Json>, ticket: &Ticket) -> Result<String, &'static str> {
    if let Some(name) = alias {
        if !wav_name(name) { return Err("output must be a portable WAV basename"); }
        file_open::check_non_mint_output(name)?;
    }
    if src.len() > MAX_RECIPE { return Err("recipe exceeds byte limit"); }
    let deadline=crate::render_budget::Deadline::start()?;
    let check=||ticket.check().and_then(|_|deadline.check());
    check()?;
    let script = recipe::parse_stream(src, assets).map_err(|error| error.reason)?;
    let reel_json = match reel {
        Some(spec) => format!(",\"reel\":{}", reel_manifest(spec, &script)?),
        None => String::new(),
    };
    let (staged, info, _lease) = render_stream_stage(assets, outputs, &script, options, &check)?;
    let name = commit_stage(outputs,&staged,alias,ticket,&check)?;
    let job = &staged.job;
    let handle = format!("{}{}", HANDLE_PREFIX, job);
    let data = format!("{{\"artifact\":{},\"handle\":{},\"job_id\":{},\"sample_format\":{},\"channels\":{},\"statistics\":{}{}}}",
        quoted(&name), quoted(&handle), quoted(job), quoted(master::format_name(&options.format)),
        options.channels.count(), info.trim(), reel_json);
    Ok(report(&data))
}


struct StemPlan { selected: Vec<usize>, output_bytes: usize, encoder_bytes_upper: usize }

fn plan_stems(script: &recipe::Recipe, value: &Json, options: &cli::ExportOptions) -> Result<StemPlan, &'static str> {
    let names = match value {
        Json::Array(items) if !items.is_empty() && items.len() <= crate::routing::MAX_BUSES => items,
        _ => return Err("stems must be a nonempty array bounded by the bus limit"),
    };
    let mut selected = Vec::with_capacity(names.len());
    for item in names {
        let name = item.string().ok_or("each stem must be a declared bus name")?;
        let slot = crate::routing::find(&script.buses, name).ok_or("stem refers to an unknown bus")?;
        if selected.contains(&slot) { return Err("duplicate stem bus"); }
        selected.push(slot);
    }
    let geometry=wave::OutputGeometry::new(script.frames as u64,options.format,options.channels.count())
        .map_err(|_|"stem output size overflow")?;
    let frame_bytes=geometry.frame_bytes();
    let wav=usize::try_from(geometry.wav_bytes()).map_err(|_|"stem output size overflow")?;
    let output_bytes=wav.checked_mul(selected.len()).ok_or("stem output size overflow")?;
    if output_bytes > MAX_STEM_OUTPUT { return Err("stems exceed the 2 GiB aggregate WAV output budget"); }
    let encoder_bytes_upper = crate::effects::MAX_BLOCK_FRAMES * frame_bytes * selected.len();
    Ok(StemPlan { selected, output_bytes, encoder_bytes_upper })
}


struct StemFile {
    staged: Stage,
    file: std::fs::File,
    encoder: master::StreamEncoder,
}


fn stage_stems(
    assets: &Path, outputs: &Path, script: &recipe::Recipe, selected: &[usize],
    options: &cli::ExportOptions, check:&impl Fn()->Result<(),&'static str>,
) -> Result<(Vec<Stage>,crate::render_budget::Lease<'static>), &'static str> {
    check()?;
    let (plan, mut sources) = plan_stream(assets, script, true, check).map_err(|e| e.reason)?;
    let lease=crate::render_budget::reserve(plan.work.weighted_units)?;
    check()?;
    let mut sinks = Vec::with_capacity(selected.len());
    let result = (|| -> Result<(), &'static str> {
        for _ in selected {
            check()?;
            let (staged, mut file) = open_stage(outputs)?;
            let encoder = match master::StreamEncoder::new(script.rate, script.frames, options.format, options.channels,
                |bytes| file.write_all(bytes).map_err(|_| "cannot write stem WAV header")) {
                Ok(value) => value,
                Err(reason) => { drop(file); erase_stage(outputs, &staged); return Err(reason); }
            };
            sinks.push(StemFile { staged, file, encoder });
        }
        crate::stream::render_selected(script, plan, &mut sources, crate::effects::MAX_BLOCK_FRAMES, selected,
            || check(), |position, frames| {
                let sink = &mut sinks[position];
                let file = &mut sink.file;
                sink.encoder.push(frames, |bytes| file.write_all(bytes).map_err(|_| "cannot write stem block"))
            })?;
        for sink in &mut sinks {
            check()?;
            let file = &mut sink.file;
            sink.encoder.finish(|bytes| file.write_all(bytes).map_err(|_| "cannot finish stem WAV"))?;
            file.sync_data().map_err(|_| "cannot persist stem WAV; check output space")?;
        }
        check()
    })();
    let mut stages = Vec::with_capacity(sinks.len());
    for sink in sinks {
        drop(sink.file);
        stages.push(sink.staged);
    }
    if let Err(reason) = result {
        for stage in &stages { erase_stage(outputs, stage); }
        return Err(reason);
    }
    Ok((stages,lease))
}


fn commit_stems(outputs: &Path, stages: &[Stage], ticket: &Ticket) -> Result<Vec<String>, &'static str> {
    // No names escape before the whole set is complete and uncancelled. Each
    // WAV is linked in one operation and cannot replace another job's output.
    // This is not an atomic directory-wide transaction across machine crashes.
    let mut names: Vec<String> = Vec::with_capacity(stages.len());
    let result = (|| -> Result<(), &'static str> {
        ticket.commit()?;
        for stage in stages { names.push(link_stage(outputs, stage, None)?); }
        Ok(())
    })();
    if let Err(reason) = result {
        for name in &names { let _ = std::fs::remove_file(outputs.join(name.as_str()).as_path()); }
        for stage in stages { erase_stage(outputs, stage); }
        return Err(reason);
    }
    Ok(names)
}


fn evaluate_stems(
    assets: &Path, outputs: &Path, source: &str, value: &Json,
    options: &cli::ExportOptions, ticket: &Ticket,
) -> Result<String, &'static str> {
    let deadline=crate::render_budget::Deadline::start()?;
    let check=||ticket.check().and_then(|_|deadline.check());
    check()?;
    if source.len() > MAX_RECIPE { return Err("recipe exceeds byte limit"); }
    let script = recipe::parse_stream(source, assets).map_err(|error| error.reason)?;
    let plan = plan_stems(&script, value, options)?;
    let (stages,_lease) = stage_stems(assets, outputs, &script, &plan.selected, options, &check)?;
    if let Err(reason)=check(){
        for stage in &stages{erase_stage(outputs,stage);}
        return Err(reason);
    }
    let names = commit_stems(outputs, &stages, ticket)?;
    let mut rows = String::new();
    for (i, bus) in plan.selected.iter().enumerate() {
        if i > 0 { rows.push(','); }
        let handle = format!("{}{}", HANDLE_PREFIX, stages[i].job);
        rows.push_str(&format!(r#"{{"bus":{},"artifact":{},"handle":{}}}"#,
            quoted(script.buses[*bus].name.as_str()), quoted(&names[i]), quoted(&handle)));
    }
    Ok(format!(concat!(
        r#"{{"content":[{{"type":"text","text":"Stem WAV handles are in structuredContent."}}],"structuredContent":{{"#,
        r#""rate":{},"frames":{},"channels":{},"sample_format":{},"output_wav_bytes":{},"stems":[{}]"#,
        r#"}},"isError":false}}"#),
        script.rate, script.frames, options.channels.count(), quoted(master::format_name(&options.format)),
        plan.output_bytes, rows))
}


fn commit_stage(outputs:&Path,stage:&Stage,alias:Option<&str>,ticket:&Ticket,
    check:&impl Fn()->Result<(),&'static str>)->Result<String,&'static str>{
    if let Err(reason)=check().and_then(|_|ticket.commit()){
        erase_stage(outputs,stage);
        return Err(reason);
    }
    link_stage(outputs,stage,alias)
}

// Normal tiny original PCM, owner-controlled expiry and cancellation at the
// real complete/staged boundary. Not invoked from any RPC/tool request.
pub(crate) fn selftest_stream_publication()->Result<(),&'static str>{
    use std::os::unix::fs::DirBuilderExt;
    struct Owned(std::path::PathBuf);
    impl Drop for Owned{
        fn drop(&mut self){let _=std::fs::remove_dir_all(&self.0);}
    }
    let root=std::env::temp_dir().join(format!("nora-budget-selftest-{}",job_id()?));
    std::fs::DirBuilder::new().mode(0o700).create(&root).map_err(|_|"cannot create budget selftest root")?;
    let own=Owned(root);
    let assets=own.0.join("assets");
    let outputs=own.0.join("outputs");
    std::fs::create_dir(&assets).map_err(|_|"cannot create budget selftest assets")?;
    std::fs::create_dir(&outputs).map_err(|_|"cannot create budget selftest outputs")?;
    let tone=audio::Audio{sample_rate:48_000,channels:1,samples:(0..128).map(|i|(((i*7)%23) as i16-11)*700).collect()};
    std::fs::write(assets.join("Tone.wav"),wave::encode(&tone)).map_err(|_|"cannot write budget selftest tone")?;
    let text="mix 48000 512\nlayer Tone.wav 16 1000 0 0\n";
    std::fs::write(assets.join("Score.nora"),text).map_err(|_|"cannot write budget selftest score")?;
    let lookup=Json::Object(vec![("action".into(),Json::String("get".into())),("name".into(),Json::String("Score.nora".into()))]);
    let before=crate::library::run(&assets,&outputs,false,&lookup,None,None)?;
    let script=recipe::parse_stream(text,&assets).map_err(|error|error.reason)?;
    let options=cli::ExportOptions{format:wave::Format::Pcm16,channels:audio::OutputChannels::Stereo};
    let mut completed=None;
    for expiry in [false,true]{
        let queue=Queue::new();
        if !matches!(queue.submit("1",b"{}",Class::Render),Submit::Accepted){return Err("cannot admit budget selftest ticket");}
        let job=queue.take(false).ok_or("cannot take budget selftest ticket")?;
        let (stage,_,lease)=render_stream_stage(&assets,&outputs,&script,&options,&||job.ticket.check())?;
        let tmp=outputs.join(format!(".nora-{}.tmp",stage.job));
        let raw=std::fs::read(tmp).map_err(|_|"budget selftest needs a completed private stage")?;
        if raw.len()!=44+512*4 || !wave::decode(&raw)?.samples.iter().any(|&sample|sample!=0){
            return Err("budget selftest needs a nonzero staged WAV");
        }
        let expected=if expiry{"stream render reached configured elapsed deadline"}else{mcp_queue::CANCELLED};
        let own_deadline=crate::render_budget::selftest_expired_deadline();
        if !expiry{queue.cancel(&job.id);}
        let final_check=||job.ticket.check().and_then(|_|if expiry{own_deadline.check()}else{Ok(())});
        if !matches!(commit_stage(&outputs,&stage,Some("Test.wav"),&job.ticket,&final_check),Err(reason) if reason==expected){
            return Err("budget selftest failed to stop before publication");
        }
        queue.finish(&job);
        drop(lease);
        if std::fs::read_dir(&outputs).map_err(|_|"cannot check budget selftest output")?.next().is_some()
          || crate::library::run(&assets,&outputs,false,&lookup,None,None)?!=before {
            return Err("budget selftest left an output or changed the authored revision");
        }
        if completed.as_ref().map_or(false,|p|p!=&raw){return Err("budget selftest changed the staged PCM");}
        completed=Some(raw);
    }
    let ticket=Ticket::new();
    let check=||ticket.check();
    let (next,_,_lease)=render_stream_stage(&assets,&outputs,&script,&options,&check)?;
    let committed=commit_stage(&outputs,&next,Some("Test.wav"),&ticket,&check)?;
    let canonical=outputs.join(render_basename(&next.job));
    let bytes=std::fs::read(outputs.join(&committed)).map_err(|_|"budget selftest could not read later success")?;
    let meta=std::fs::symlink_metadata(&canonical).map_err(|_|"budget selftest could not locate canonical later success")?;
    let alias=std::fs::symlink_metadata(outputs.join(&committed)).map_err(|_|"budget selftest could not locate later alias")?;
    if completed.as_ref()!=Some(&bytes) || !meta.is_file() || !alias.is_file() || meta.nlink()!=2 ||
       (meta.dev(),meta.ino())!=(alias.dev(),alias.ino()) ||
        crate::library::run(&assets,&outputs,false,&lookup,None,None)?!=before ||
        std::fs::read_dir(&outputs).map_err(|_|"cannot check budget selftest output")?.count()!=2{
        return Err("budget selftest did not preserve later playback and authored revision");
    }
    Ok(())
}

// Eval streams one private WAV. No block files and no early publication.

fn render_stream_stage(
    assets: &Path, outputs: &Path, script: &recipe::Recipe,
    options: &cli::ExportOptions, check:&impl Fn()->Result<(),&'static str>,
) -> Result<(Stage,String,crate::render_budget::Lease<'static>), &'static str> {
    check()?;
    let (plan,sources) = plan_stream(assets,script,true,check).map_err(|e| e.reason)?;
    let lease=crate::render_budget::reserve(plan.work.weighted_units)?;
    check()?;
    let (stage,info)=stage_with(outputs, |file|crate::stream_io::write(file,script,plan,sources,options,check))?;
    Ok((stage,info,lease))
}


fn batch_recipes(args: &Json, assets: &Path, ticket: &Ticket) -> Result<Vec<recipe::Recipe>, &'static str> {
    let items = match args.get("recipes") {
        Some(Json::Array(items)) if !items.is_empty() && items.len() <= MAX_BATCH => items,
        _ => return Err("recipes must contain 1 to 32 recipe strings"),
    };
    let mut scripts = Vec::with_capacity(items.len());
    let mut frames = 0;
    for item in items {
        ticket.check()?;
        let source = item.string().ok_or("batch requires recipe strings")?;
        if source.len() > MAX_RECIPE { return Err("recipe exceeds byte limit"); }
        let script = recipe::parse(source, assets)?;
        if script.frames == 0 || script.frames > MAX_FRAMES - frames {
            return Err("batch output exceeds 2880000 frames or has an empty recipe");
        }
        if script.rate < 8000 || script.rate > 96000 { return Err("invalid batch sample rate"); }
        frames += script.frames;
        scripts.push(script);
    }
    Ok(scripts)
}


struct Take { staged: Stage, peak: u64, clipped: usize }


fn stage_take(outputs: &Path, mix: &audio::Mix, options: &cli::ExportOptions, ticket: &Ticket) -> Result<Take, &'static str> {
    ticket.check()?;
    let (bytes, _, peak, clipped) = cli::encode_result(mix, options)?;
    Ok(Take { staged: stage(outputs, &bytes, || ticket.check())?, peak, clipped })
}


fn complete_takes(outputs: &Path, staged: Vec<Result<Take, &'static str>>, ticket: &Ticket,
    decoded: usize, decoded_bytes: usize, hits: usize, options: &cli::ExportOptions,
) -> Result<String, &'static str> {
    // Keep staged WAVs private until the *whole request* reaches its commit
    // edge. The existing frame cap bounds staging at 2,880,000 x 8 bytes
    // of PCM plus at most 32 WAV headers.
    if let Err(reason) = ticket.commit() {
        for r in &staged { if let Ok(take) = r { erase_stage(outputs, &take.staged); } }
        return Err(reason);
    }
    let mut takes = String::new();
    let mut completed = 0;
    let requested = staged.len();
    let key = if matches!(&options.format, wave::Format::Pcm16) { "peak_pcm" } else { "peak_q20_pcm" };
    for (i, item) in staged.iter().enumerate() {
        let result = match item {
            Ok(take) => link_stage(outputs, &take.staged, None).map(|name| {
                let handle = format!("{}{}", HANDLE_PREFIX, take.staged.job);
                format!("{{\"index\":{},\"artifact\":{},\"handle\":{},\"{}\":{},\"clipped_samples\":{}}}",
                    i, quoted(&name), quoted(&handle), key, take.peak, take.clipped)
            }),
            Err(reason) => Err(*reason),
        };
        completed += append_take(&mut takes, i, result);
    }
    Ok(batch_report(&takes, completed, requested, decoded, decoded_bytes, hits, options))
}

fn preflight_error(error: &recipe::Diagnostic) -> String {
    let line = if error.line == 0 { "null".to_string() } else { error.line.to_string() };
    let named=error.resource.as_deref().map(|name|format!("could not read the scoped clip {}",name));
    let detail=named.as_deref().unwrap_or(error.reason);
    let message = if error.line == 0 { format!("{}: {}", error.field, detail) }
        else { format!("Line {} ({}): {}", error.line, error.field, detail) };
    let resource = error.resource.as_deref()
        .map_or_else(String::new,|name|format!(",\"resource\":{}",quoted(name)));
    format!("{{\"content\":[{{\"type\":\"text\",\"text\":{}}}],\"structuredContent\":{{\"ok\":false,\"line\":{},\"field\":{},\"error\":{}{}}},\"isError\":true}}",
        quoted(&message), line, quoted(error.field), quoted(error.reason), resource)
}


fn estimate(assets:&Path,script:&recipe::Recipe,check:&impl Fn()->Result<(),&'static str>)
    ->Result<crate::preflight::Work,recipe::Diagnostic>{
    plan_stream(assets,script,false,check).map(|(plan,_)|plan.work)
}

fn plan_stream(assets:&Path,script:&recipe::Recipe,keep:bool,check:&impl Fn()->Result<(),&'static str>)
    ->Result<(crate::preflight::Plan,Vec<crate::stream::Source>),recipe::Diagnostic>{
    let limits = crate::preflight::Limits { asset_bytes: MAX_INPUT, job_bytes: MAX_JOB_INPUT,
                                           decoded_bytes: MAX_RESIDENT_DECODED };
    crate::stream_io::plan(script,assets,&limits,keep,|name|{
        let (file,length) = open_source(assets,name)?;
        Ok(crate::stream_io::Opened { file,length,flac:flac_name(name) })
    },check)
}

pub(crate) fn validate_recipe(assets: &Path, text: &str) -> Result<(), &'static str> {
    let deadline=crate::render_budget::Deadline::start()?;
    let check=||deadline.check();
    check()?;
    let script = recipe::parse_stream(text, assets).map_err(|error| error.reason)?;
    estimate(assets,&script,&check).map_err(|e|e.reason)?;
    check()
}

// Read exactly one complete source version using the same bounded local
// library reader as get. No output path, archive member or remote URL can
// become a recipe source; selected dependencies keep the existing scope.

fn with_recipe_source(
    assets: &Path, args: &Json,
    use_source: impl FnOnce(&str) -> Result<String, &'static str>,
) -> Result<String, &'static str> {
    match (args.get("recipe"), args.get("recipe_file")) {
        (Some(inline), None) => use_source(inline.string().ok_or("expected recipe string")?),
        (None, Some(file)) => {
            let name = file.string().filter(|name| crate::file_open::scoped_name(name, ".nora"))
                .ok_or("recipe_file must be a portable .nora basename")?;
            let bytes = crate::library::read(assets, name, MAX_RECIPE)?;
            use_source(crate::library::source(&bytes)?)
        },
        _ => Err("provide exactly one of recipe or recipe_file"),
    }
}


fn preflight(assets:&Path,args:&Json,source:&str,ticket:&Ticket)->Result<String,&'static str>{
    let deadline=crate::render_budget::Deadline::start()?;
    let check=||ticket.check().and_then(|_|deadline.check());
    check()?;
    if source.len() > MAX_RECIPE { return Err("recipe exceeds byte limit"); }
    let options = render_options(args)?;
    let script = match recipe::parse_stream(source, assets) {
        Ok(script) => script,
        Err(error) => return Ok(preflight_error(&error)),
    };
    let stem_fields = if let Some(value) = args.get("stems") {
        let plan = match plan_stems(&script, value, &options) {
            Ok(plan) => plan,
            Err(reason) => return Ok(preflight_error(&recipe::Diagnostic::new(0, "stems", reason))),
        };
        format!(r#","stem_count":{},"output_wav_bytes":{},"stem_encoder_bytes_upper":{}"#,
            plan.selected.len(), plan.output_bytes, plan.encoder_bytes_upper)
    } else { String::new() };
    let work = match estimate(assets,&script,&check) {
        Ok(work) => work,
        Err(error) => return Ok(preflight_error(&error)),
    };
    let channels = options.channels.count() as usize;
    let output = script.frames * channels * options.format.bytes() as usize;
    check()?;
    let policy_fields=crate::render_budget::report(work.weighted_units)?;
    let summary = "Recipe and audio headers passed. No audio frames were read or rendered.";
    Ok(format!(concat!(
        "{{\"content\":[{{\"type\":\"text\",\"text\":{}}}],\"structuredContent\":{{",
        "\"ok\":true,\"rate\":{},\"frames\":{},\"channels\":{},\"sample_format\":{},",
        "\"output_pcm_bytes\":{},\"assets\":{},\"input_read_bytes_est\":{},\"decoded_audio_bytes_est\":{},",
        "\"flac_index_bytes_upper\":{},\"flac_initial_work_units_upper\":{},",
        "\"frame_visits\":{},\"resampler_work_units\":{},\"voice_work_units\":{},\"voice_bytes_peak_est\":{},\"bus_work_units\":{},",
        "\"q20_bus_bytes_upper\":{},\"room_effects\":{},\"room_budget_checked\":{},\"pcm_checked\":false{}{}",
        "}},\"isError\":false}}"),
        quoted(summary), script.rate, script.frames, channels, quoted(master::format_name(&options.format)),
        output, work.assets, work.input_bytes, work.decoded_bytes, work.flac_index_bytes, work.flac_initial_work_upper,
        work.frame_visits, work.filter_units,
        work.synth_units, work.voice_bytes_peak, work.bus_units, work.bus_bytes_upper, work.room_effects, work.room_effects == 0,
        stem_fields,policy_fields))
}


fn batch(assets: &Path, outputs: &Path, args: &Json, ticket: &Ticket) -> Result<String, &'static str> {
    // Validate all syntax, output sizes, and clocks before publishing anything.
    // Operational failures are per take; the session still charges attempted work.
    let scripts = batch_recipes(args, assets, ticket)?;
    let options = render_options(args)?;
    let input_budget=std::cell::Cell::new(MAX_JOB_INPUT);
    let mut flac_work = flac::MAX_JOB_DECODE_WORK;
    let mut session=cli::RenderSession::new(|name:&str,resident|{
        let mut left=input_budget.get();
        let r=load(assets,name,&mut left,resident,&mut flac_work,ticket);
        input_budget.set(left);
        r
    });
    let mut staged = Vec::with_capacity(scripts.len());
    for script in &scripts {
        if ticket.check().is_err() { break; }
        let result = session.render(script,assets,&input_budget,||ticket.check())
            .and_then(|mix| stage_take(outputs, &mix, &options, ticket));
        staged.push(result);
    }
    complete_takes(outputs, staged, ticket, session.decoded_count(), session.decoded_bytes(), session.cache_hits(), &options)
}

fn append_take(receipts: &mut String, index: usize, result: Result<String, &'static str>) -> usize {
    if index > 0 { receipts.push(','); }
    match result {
        Ok(receipt) => {
            receipts.push_str(&receipt);
            1
        }
        Err(reason) => {
            receipts.push_str(&format!("{{\"index\":{},\"error\":{}}}", index, quoted(reason)));
            0
        }
    }
}

fn batch_report(takes: &str, completed: usize, requested: usize, decoded_count: usize, decoded_bytes: usize, cache_hits: usize, options: &cli::ExportOptions) -> String {
    let summary = format!("Rendered {}/{} takes. Read structuredContent for handles and errors.", completed, requested);
    format!("{{\"content\":[{{\"type\":\"text\",\"text\":{}}}],\"structuredContent\":{{\"takes\":[{}],\"sample_format\":{},\"channels\":{},\"decoded_assets\":{},\"decoded_bytes\":{},\"cache_hits\":{}}},\"isError\":false}}",
        quoted(&summary), takes, quoted(master::format_name(&options.format)), options.channels.count(),
        decoded_count, decoded_bytes, cache_hits)
}

#[derive(Clone, Copy, PartialEq)]
enum SweepField {
    Start,
    Gain,
    Pan,
    SourceIn,
    SourceOut,
    FadeIn,
    FadeOut,
    Frequency,
    DriveDb,
    TrimDb,
    WetMilli,
    ModCenter,
    ModDepth,
    ModRate,
    ModFeedback,
    ModSpread,
    TransitionStart,
    TransitionEnd,
}

#[derive(Clone, Copy, PartialEq)]
enum SweepSite {
    Layer(usize),
    Effect(usize, usize),
}

struct SweepTarget {
    site: SweepSite,
    field: SweepField,
}

fn sweep_site(target: &Json, script: &recipe::Recipe) -> Result<SweepTarget, &'static str> {
    if target.only(&["layer", "field"]) {
        let index = target.frame("layer").ok_or("sweep layer must be a zero-based integer index")?;
        let layer = script.layers.get(index).ok_or("sweep layer index outside recipe")?;
        let field = match target.field("field") {
            Some("start_frame") => SweepField::Start,
            Some("gain_milli") => SweepField::Gain,
            Some("pan_milli") => SweepField::Pan,
            Some("source_in_frame") => SweepField::SourceIn,
            Some("source_out_frame") => SweepField::SourceOut,
            Some("fade_in_frames") => SweepField::FadeIn,
            Some("fade_out_frames") => SweepField::FadeOut,
            _ => return Err("unsupported layer sweep field"),
        };
        if layer.note.is_some() && !matches!(field, SweepField::Pan | SweepField::Gain) {
            return Err("notes can only sweep resolved gain and pan");
        }
        if layer.transition_source_rate.is_some() && matches!(field, SweepField::Start | SweepField::SourceIn | SweepField::SourceOut) {
            return Err("cannot sweep the computed start or authored crop of a recorded transition");
        }
        if (layer.from_previous || layer.required_end.is_some())
            && matches!(field, SweepField::Start | SweepField::FadeIn | SweepField::FadeOut) {
            return Err("sweep cannot change a linked crossfade start or fade");
        }
        return Ok(SweepTarget { site: SweepSite::Layer(index), field });
    }
    if !target.only(&["bus", "effect", "field"]) {
        return Err("sweep target must identify one layer or one bus effect");
    }
    let bus_name = target.field("bus").ok_or("sweep effect must name a bus")?;
    let bus = crate::routing::find(&script.buses, bus_name).ok_or("unknown sweep bus")?;
    let index = target.frame("effect").ok_or("sweep effect must be a zero-based integer index")?;
    let effect = script.buses[bus].effects.get(index).ok_or("sweep effect index outside bus")?;
    use crate::routing::EffectSpec::*;
    let field = match (target.field("field"), effect) {
        (Some("frequency_hz"), LowPass(..) | HighPass(..) | Peaking(..)) => SweepField::Frequency,
        (Some("drive_db"), Drive(..)) => SweepField::DriveDb,
        (Some("trim_db"), Drive(..)) => SweepField::TrimDb,
        (Some("wet_milli"), Drive(..) | Room(crate::room::Spec::Modulated(_))) => SweepField::WetMilli,
        (Some("center_us"), Room(crate::room::Spec::Modulated(_))) => SweepField::ModCenter,
        (Some("depth_us"), Room(crate::room::Spec::Modulated(_))) => SweepField::ModDepth,
        (Some("rate_mhz"), Room(crate::room::Spec::Modulated(_))) => SweepField::ModRate,
        (Some("feedback_milli"), Room(crate::room::Spec::Modulated(_))) => SweepField::ModFeedback,
        (Some("spread_deg"), Room(crate::room::Spec::Modulated(_))) => SweepField::ModSpread,
        (Some("transition_start_frame"), GainTransition(_)) => SweepField::TransitionStart,
        (Some("transition_end_frame"), GainTransition(_)) => SweepField::TransitionEnd,
        _ => return Err("sweep field does not apply to this effect"),
    };
    Ok(SweepTarget { site: SweepSite::Effect(bus, index), field })
}

fn sweep_targets(args: &Json, script: &recipe::Recipe) -> Result<Vec<SweepTarget>, &'static str> {
    let targets = match args.get("vary") {
        Some(Json::Array(targets)) if !targets.is_empty() && targets.len() <= MAX_SWEEP_FIELDS => targets,
        _ => return Err("vary must contain 1 to 12 layer or effect fields"),
    };
    let mut selected: Vec<SweepTarget> = Vec::with_capacity(targets.len());
    for target in targets {
        let selected_target = sweep_site(target, script)?;
        if selected.iter().any(|previous| previous.site == selected_target.site && previous.field == selected_target.field) {
            return Err("duplicate sweep target");
        }
        selected.push(selected_target);
    }
    Ok(selected)
}

fn sweep_rows(args: &Json, targets: &[SweepTarget], frames: usize, rate: u32) -> Result<Vec<Vec<i64>>, &'static str> {
    let variants = match args.get("variants") {
        Some(Json::Array(variants)) if !variants.is_empty() && variants.len() <= MAX_BATCH => variants,
        _ => return Err("variants must contain 1 to 32 parameter rows"),
    };
    if frames == 0 || variants.len() > MAX_FRAMES / frames {
        return Err("sweep output exceeds 2880000 frames or has an empty recipe");
    }
    let mut rows = Vec::with_capacity(variants.len());
    for variant in variants {
        let params = match variant {
            Json::Array(params) if params.len() == targets.len() => params,
            _ => return Err("each variant must have one integer per sweep field"),
        };
        let mut row = Vec::with_capacity(params.len());
        for (value, target) in params.iter().zip(targets.iter()) {
            let value = match value {
                Json::Number(text) => text.parse::<i64>().map_err(|_| "sweep values must be integers")?,
                _ => return Err("sweep values must be integers"),
            };
            let valid = match target.field {
                SweepField::Gain => value >= -4000 && value <= 4000,
                SweepField::Pan => value >= -1000 && value <= 1000,
                SweepField::Start | SweepField::TransitionStart | SweepField::TransitionEnd =>
                    value >= 0 && value < frames as i64,
                SweepField::Frequency => value >= 10 && value < (rate as i64 + 1) / 2,
                SweepField::DriveDb => value >= 0 && value <= crate::drive::MAX_DRIVE_DB as i64,
                SweepField::TrimDb => value >= crate::drive::MIN_TRIM_DB as i64 && value <= 0,
                SweepField::WetMilli => value >= 0 && value <= crate::drive::MAX_WET_MILLI as i64,
                SweepField::ModCenter => value >= crate::moddelay::MIN_DELAY_US as i64 && value <= crate::moddelay::MAX_DELAY_US as i64,
                SweepField::ModDepth => value >= 0 && value <= crate::moddelay::MAX_DELAY_US as i64,
                SweepField::ModRate => value >= 1 && value <= crate::moddelay::MAX_RATE_MHZ as i64,
                SweepField::ModFeedback => value >= -(crate::moddelay::MAX_FEEDBACK_MILLI as i64) && value <= crate::moddelay::MAX_FEEDBACK_MILLI as i64,
                SweepField::ModSpread => value >= 0 && value <= crate::moddelay::MAX_SPREAD_DEG as i64,
                SweepField::FadeIn | SweepField::FadeOut => value >= 0 && value <= frames as i64,
                SweepField::SourceIn => value >= 0 && value < audio::MAX_FRAMES as i64,
                SweepField::SourceOut => value > 0 && value <= audio::MAX_FRAMES as i64,
            };
            if !valid { return Err("sweep value outside its field range"); }
            row.push(value);
        }
        rows.push(row);
    }
    Ok(rows)
}

fn set_sweep_values(script: &mut recipe::Recipe, targets: &[SweepTarget], row: &[i64]) -> Result<(), &'static str> {
    for (target, value) in targets.iter().zip(row.iter()) {
        match target.site {
            SweepSite::Layer(index) => {
                let layer = script.layers.get_mut(index).ok_or("sweep layer index outside recipe")?;
                match target.field {
                    SweepField::Start => layer.start = *value as usize,
                    SweepField::Gain => layer.gain = *value,
                    SweepField::Pan => layer.pan = *value,
                    SweepField::SourceIn => layer.source_in = *value as usize,
                    SweepField::SourceOut => layer.source_out = Some(*value as usize),
                    SweepField::FadeIn => layer.fade_in = *value as usize,
                    SweepField::FadeOut => layer.fade_out = *value as usize,
                    _ => return Err("unsupported layer sweep field"),
                }
            }
            SweepSite::Effect(bus, index) => {
                let effect = script.buses[bus].effects.get_mut(index).ok_or("sweep effect index outside bus")?;
                use crate::routing::EffectSpec::*;
                match (target.field, effect) {
                    (SweepField::Frequency, LowPass(hz, _) | HighPass(hz, _) | Peaking(hz, _, _)) =>
                        *hz = (*value as u32) as f64,
                    (SweepField::DriveDb, Drive(boost, _, _)) => *boost = (*value as i32) as f64,
                    (SweepField::TrimDb, Drive(_, trim, _)) => *trim = (*value as i32) as f64,
                    (SweepField::WetMilli, Drive(_, _, wet)) => *wet = *value as u32,
                    (field, Room(crate::room::Spec::Modulated(settings))) => match field {
                        SweepField::ModCenter => settings.center_us = *value as u32,
                        SweepField::ModDepth => settings.depth_us = *value as u32,
                        SweepField::ModRate => settings.rate_mhz = *value as u32,
                        SweepField::ModFeedback => settings.feedback_milli = *value as i32,
                        SweepField::WetMilli => settings.wet_milli = *value as u32,
                        SweepField::ModSpread => settings.spread_deg = *value as u32,
                        _ => return Err("sweep field does not apply to this effect"),
                    },
                    (SweepField::TransitionStart, GainTransition(transition)) => transition.start = *value as usize,
                    (SweepField::TransitionEnd, GainTransition(transition)) => transition.end = *value as usize,
                    _ => return Err("sweep field does not apply to this effect"),
                }
            }
        }
    }
    // Validate coupled fields together; the intermediate sequence of updates
    // may temporarily have the same start/end even for a valid row.
    for bus in &script.buses {
        for effect in &bus.effects {
            match effect {
                crate::routing::EffectSpec::GainTransition(transition) => transition.validate(script.frames)?,
                crate::routing::EffectSpec::Room(crate::room::Spec::Modulated(settings)) => settings.validate(script.rate)?,
                _ => (),
            }
        }
    }
    for layer in &script.layers {
        if layer.source_out.map_or(false, |end| end <= layer.source_in) {
            return Err("sweep source out must be greater than source in");
        }
    }
    Ok(())
}


fn sweep(assets: &Path, outputs: &Path, args: &Json, ticket: &Ticket) -> Result<String, &'static str> {
    let source = args.field("recipe").ok_or("expected a sweep recipe")?;
    let options = render_options(args)?;
    if source.len() > MAX_RECIPE { return Err("recipe exceeds byte limit"); }
    let mut script = recipe::parse(source, assets)?;
    if script.rate < 8000 || script.rate > 96000 { return Err("invalid sweep sample rate"); }
    let targets = sweep_targets(args, &script)?;
    let rows = sweep_rows(args, &targets, script.frames, script.rate)?;
    // Preflight every row before publishing. Every row replaces every selected field.
    for row in &rows { set_sweep_values(&mut script, &targets, row)?; }
    let input_budget=std::cell::Cell::new(MAX_JOB_INPUT);
    let mut flac_work = flac::MAX_JOB_DECODE_WORK;
    let mut session=cli::RenderSession::new(|name:&str,resident|{
        let mut left=input_budget.get();
        let r=load(assets,name,&mut left,resident,&mut flac_work,ticket);
        input_budget.set(left);
        r
    });
    let mut staged = Vec::with_capacity(rows.len());
    for row in &rows {
        if ticket.check().is_err() { break; }
        let result = set_sweep_values(&mut script, &targets, row)
            .and_then(|_| session.render(&script,assets,&input_budget,||ticket.check()))
            .and_then(|mix| stage_take(outputs, &mix, &options, ticket));
        staged.push(result);
    }
    complete_takes(outputs, staged, ticket, session.decoded_count(), session.decoded_bytes(), session.cache_hits(), &options)
}


pub(crate) fn read_layout(file: &mut std::fs::File, length: usize, budget: &mut usize) -> Result<wave::Layout, &'static str> {
    wave::scan_layout(length, |offset, bytes| crate::stream_io::read_at(file, offset, bytes, budget))
}


pub(crate) fn read_clip(
    file: &mut std::fs::File, layout: &wave::Layout, start: usize, count: usize,
    budget: &mut usize, resident: usize, passive: bool,
) -> Result<master::SourceAudio, &'static str> {
    let frames = layout.frames();
    if start > frames || count > frames - start { return Err("window outside WAV frame range"); }
    let width = layout.frame_bytes();
    let bytes = count * width;
    if bytes > *budget { return Err("asset or cumulative job input exceeds byte limit"); }
    if master::decoded_bytes(bytes, &layout.format) > resident {
        return Err("session decoded PCM byte limit exceeded");
    }
    let mut payload = vec![0u8; bytes];
    crate::stream_io::read_at(file, layout.offset + start * width, &mut payload, budget)?;
    master::decode_payload(&payload, layout, passive)
}


pub(crate) fn read_flac_at(file: &mut std::fs::File, offset: usize, bytes: &mut [u8]) -> Result<(), &'static str> {
    file.seek(SeekFrom::Start(offset as u64)).map_err(|_| "cannot seek FLAC input")?;
    file.read_exact(bytes).map_err(|_| "truncated FLAC input")
}


pub(crate) fn read_flac_layout(file: &mut std::fs::File, length: usize) -> Result<flac::Layout, &'static str> {
    flac::scan_layout(length, |offset, bytes| read_flac_at(file, offset, bytes))
}

fn source_window(
    range: Option<(usize, usize)>, frames: usize, rate: u32, channels: u16,
    audition_as_file: Option<bool>,
) -> Result<(usize, usize), &'static str> {
    let (start, count) = range.unwrap_or((0, frames));
    if range.is_some() && count == 0 { return Err("window frame count must be positive"); }
    match audition_as_file {
        Some(true) if count > MAX_ARTIFACT_SECONDS * rate as usize => {
            return Err("audition artifact exceeds four seconds");
        }
        Some(false) if count > MAX_PREVIEW_PCM / (channels as usize * 2) => {
            return Err("preview exceeds PCM byte limit");
        }
        _ => {}
    }
    Ok((start, count))
}


fn read_source(
    dir: &Path, name: &str, range: Option<(usize, usize)>,
    budget: &mut usize, resident: usize, flac_work: &mut usize,
    passive: bool, artifact: bool, audition_as_file: Option<bool>,
) -> Result<(master::SourceAudio, usize), &'static str> {
    read_source_checked(dir, name, range, budget, resident, flac_work, passive, artifact, audition_as_file, &|| Ok(()))
}


fn read_source_checked(
    dir: &Path, name: &str, range: Option<(usize, usize)>,
    budget: &mut usize, resident: usize, flac_work: &mut usize,
    passive: bool, artifact: bool, audition_as_file: Option<bool>, check: &impl Fn() -> Result<(), &'static str>,
) -> Result<(master::SourceAudio, usize), &'static str> {
    check()?;
    let (mut file, length) = open_audio_source(dir, name, artifact)?;
    if flac_name(name) {
        if length > *budget { return Err("asset or cumulative job input exceeds byte limit"); }
        *budget -= length;
        let layout = read_flac_layout(&mut file, length)?;
        let (start, count) = source_window(range, layout.frames, layout.rate, layout.channels, audition_as_file)?;
        if start > layout.frames || count > layout.frames - start { return Err("window outside FLAC frame range"); }
        if layout.decoded_bytes(count) > resident { return Err("session decoded PCM byte limit exceeded"); }
        let limit = (*flac_work).min(flac::MAX_DECODE_WORK);
        if layout.frames > limit / layout.channels as usize { return Err("FLAC decode work limit exceeded"); }
        let clip = flac::decode_source_window(length, &layout, start, count, flac_work, check,
            |offset, bytes| read_flac_at(&mut file, offset, bytes))?;
        return Ok((clip, layout.frames));
    }
    let layout = read_layout(&mut file, length, budget)?;
    let frames = layout.frames();
    let (start, count) = source_window(range, frames, layout.rate, layout.channels, audition_as_file)?;
    let clip = read_clip(&mut file, &layout, start, count, budget, resident, passive)?;
    Ok((clip, frames))
}

fn base64(bytes: &[u8]) -> String {
    let symbols = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut encoded = String::with_capacity(((bytes.len() + 2) / 3) * 4);
    let mut first = 0;
    while first < bytes.len() {
        let a = bytes[first] as usize;
        let b = bytes.get(first + 1).copied().unwrap_or(0) as usize;
        let c = bytes.get(first + 2).copied().unwrap_or(0) as usize;
        encoded.push(symbols[a >> 2] as char);
        encoded.push(symbols[((a & 3) << 4) | (b >> 4)] as char);
        encoded.push(if first + 1 < bytes.len() { symbols[((b & 15) << 2) | (c >> 6)] as char } else { '=' });
        encoded.push(if first + 2 < bytes.len() { symbols[c & 63] as char } else { '=' });
        first += 3;
    }
    encoded
}

fn audio_block(clip: &audio::Audio) -> String {
    let data = base64(&wave::encode(clip));
    // Only base64 alphabet characters can reach data; do not re-scan it for JSON escapes.
    format!("{{\"type\":\"audio\",\"mimeType\":\"audio/wav\",\"data\":\"{}\"}}", data)
}

fn artifact_delivery(args: &Json) -> Result<bool, &'static str> {
    match args.get("delivery") {
        None => Ok(false),
        Some(value) => match value.string() {
            Some("audio") => Ok(false),
            Some("artifact") => Ok(true),
            _ => Err("delivery must be audio or artifact"),
        },
    }
}


fn store_audition(outputs: &Path, clip: &audio::Audio) -> Result<(String, String), &'static str> {
    let staged = stage(outputs, &wave::encode(clip), || Ok(()))?;
    let filename = link_stage(outputs, &staged, None)?;
    Ok((filename, format!("{}{}", HANDLE_PREFIX, staged.job)))
}


fn preview(dir: &Path, outputs: &Path, name: &str, start: usize, count: usize, as_artifact: bool, artifact: bool) -> Result<String, &'static str> {
    let mut raw_budget = MAX_INPUT;
    let mut flac_work = flac::MAX_DECODE_WORK;
    let (source, source_frames) = read_source(dir, name, Some((start, count)),
        &mut raw_budget, MAX_RESIDENT_DECODED, &mut flac_work, true, artifact, Some(as_artifact))?;
    let format = source.format_name();
    let shift = master::preview_shift(&source);
    let clip = master::preview_pcm16(source, shift);
    let derivative = if format == "pcm16" { String::new() }
        else { format!(",\"source_format\":{},\"audition_shift\":{}", quoted(format), shift) };
    if as_artifact {
        let (artifact, handle) = store_audition(outputs, &clip)?;
        let info = format!("{{\"artifact\":{},\"handle\":{},\"mime_type\":\"audio/wav\",\"rate\":{},\"channels\":{},\"source_frames\":{},\"start_frame\":{},\"frame_count\":{}{}}}",
            quoted(&artifact), quoted(&handle), clip.sample_rate, clip.channels, source_frames, start, count, derivative);
        return Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"WAV window saved. See structuredContent for its handle.\"}}],\"structuredContent\":{},\"isError\":false}}", info));
    }
    let info = format!("{{\"rate\":{},\"channels\":{},\"source_frames\":{},\"start_frame\":{},\"frame_count\":{}{}}}",
        clip.sample_rate, clip.channels, source_frames, start, count, derivative);
    Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":{}}},{}],\"structuredContent\":{},\"isError\":false}}",
        quoted(&info), audio_block(&clip), info))
}


fn preview_selection(assets: &Path, outputs: &Path, args: &Json) -> Result<String, &'static str> {
    let start = args.frame("start_frame").ok_or("start_frame must be a non-negative integer")?;
    let count = args.frame("frame_count").ok_or("frame_count must be a positive integer")?;
    let as_artifact = artifact_delivery(args)?;
    match (args.get("asset"), args.get("artifact")) {
        (Some(a), None) => preview(assets, outputs, a.string().ok_or("expected an asset name")?, start, count, as_artifact, false),
        (None, Some(a)) => {
            let name = artifact_name(a.string().ok_or("expected an artifact handle")?)?;
            preview(outputs, outputs, &name, start, count, as_artifact, true)
        }
        _ => Err("provide exactly one of asset or artifact"),
    }
}

fn finite_number(value: Option<f64>) -> String {
    match value {
        Some(value) if value.is_finite() => format!("{:.6}", value),
        _ => "null".to_string(),
    }
}

fn integer_option(args: &Json, name: &str, default: usize, maximum: usize) -> Result<usize, &'static str> {
    if args.get(name).is_none() { return Ok(default); }
    let number = args.frame(name).ok_or("analysis limits must be integers")?;
    if number > maximum { return Err("analysis bin or rail limit is too large"); }
    Ok(number)
}

fn meter_report(measured: Option<analysis::ProgrammeReport>) -> String {
    let Some(measured) = measured else { return "null".to_string(); };
    let peak = match measured.peak {
        Ok(peak) => format!("{{\"dbtp\":{}}}", finite_number(peak.max_dbtp)),
        Err(reason) => format!("{{\"dbtp\":null,\"unavailable\":{}}}", quoted(reason)),
    };
    let loudness = match measured.loudness {
        Ok(loudness) => format!("{{\"lufs\":{},\"complete_blocks\":{},\"gated_blocks\":{}}}",
            finite_number(loudness.integrated_lufs), loudness.complete_blocks, loudness.gated_blocks),
        Err(reason) => format!("{{\"lufs\":null,\"unavailable\":{}}}", quoted(reason)),
    };
    format!("{{\"true_peak\":{},\"loudness\":{}}}", peak, loudness)
}

fn rail_list(locations: &[analysis::RailLocation], start: usize) -> String {
    let mut rails = String::new();
    for (i, rail) in locations.iter().enumerate() {
        if i > 0 { rails.push(','); }
        rails.push_str(&format!("[{},{}]", rail.channel, start + rail.frame));
    }
    rails
}

fn report_wide(measured: analysis::WideSummary, rate: u32, sample_format: &str,
               start: usize, meters: String) -> Result<String, &'static str> {
    let mut channels = String::new();
    for (i, channel) in measured.channels.iter().enumerate() {
        if i > 0 { channels.push(','); }
        channels.push_str(&format!("{{\"peak_q20_pcm\":{},\"rms\":{:.12},\"dc\":{:.12},\"crest_db\":{},\"rail_samples\":{},\"over_full_scale_samples\":{}}}",
            quoted(&channel.peak_q20_pcm.to_string()), channel.rms, channel.dc,
            finite_number(channel.crest_db), channel.rail_samples, channel.over_full_scale));
    }
    let mut waveform = String::new();
    for (i, bin) in measured.waveform.iter().enumerate() {
        if i > 0 { waveform.push(','); }
        waveform.push_str(&format!("[{},{},{},{},{}]", bin.channel, start + bin.first_frame,
            start + bin.end_frame, quoted(&bin.min_q20_pcm.to_string()), quoted(&bin.max_q20_pcm.to_string())));
    }
    let rails = rail_list(&measured.rail_locations, start);
    Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"See structuredContent for waveform and measurements.\"}}],\"structuredContent\":{{\"rate\":{},\"sample_format\":{},\"start_frame\":{},\"frames\":{},\"channels\":[{}],\"waveform\":[{}],\"waveform_units\":\"q20_pcm16\",\"rail_locations\":[{}],\"omitted_rail_locations\":{},\"meters\":{}}},\"isError\":false}}",
        rate, quoted(sample_format), start, measured.frames, channels, waveform,
        rails, measured.omitted_rail_locations, meters))
}

fn report_pcm16(report: analysis::Summary, start: usize, meters: String) -> Result<String, &'static str> {
    let mut channels = String::new();
    for (i, channel) in report.channels.iter().enumerate() {
        if i > 0 { channels.push(','); }
        let energy = channel.sum_squares_pcm.to_string();
        channels.push_str(&format!("{{\"peak_pcm\":{},\"sum_pcm\":{},\"sum_squares_pcm\":{},\"rms\":{},\"dc\":{},\"crest_db\":{},\"rail_samples\":{}}}",
            channel.peak_pcm, channel.sum_pcm, quoted(&energy), finite_number(Some(channel.rms)),
            finite_number(Some(channel.dc)), finite_number(channel.crest_db), channel.rail_samples));
    }
    let mut waveform = String::new();
    for (i, bin) in report.waveform.iter().enumerate() {
        if i > 0 { waveform.push(','); }
        waveform.push_str(&format!("[{},{},{},{},{}]", bin.channel, start + bin.first_frame,
            start + bin.end_frame, bin.min_pcm, bin.max_pcm));
    }
    let rails = rail_list(&report.rail_locations, start);
    Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"See structuredContent for waveform and measurements.\"}}],\"structuredContent\":{{\"rate\":{},\"sample_format\":\"pcm16\",\"start_frame\":{},\"frames\":{},\"channels\":[{}],\"waveform\":[{}],\"rail_locations\":[{}],\"omitted_rail_locations\":{},\"meters\":{}}},\"isError\":false}}",
        report.sample_rate, start, report.frames, channels, waveform, rails, report.omitted_rail_locations, meters))
}


fn scan_analyze(rate: u32, channels: u16, format: &'static str, start: usize, count: usize,
                bins: usize, rails: usize, meters: bool, ticket: &Ticket,
                mut read: impl FnMut(usize, usize) -> Result<master::SourceAudio, &'static str>) -> Result<String, &'static str> {
    let channels = channels as usize;
    let mut scan = analysis::Scan::new(rate, count, channels, bins, rails, format == "pcm16", format == "pcm24")?;
    let mut programme = if meters { Some(analysis::Programme::new(rate, channels, format == "pcm16")) } else { None };
    let mut at = 0;
    while at < count {
        ticket.check()?;
        let span = (count - at).min(ANALYSIS_BLOCK_FRAMES);
        let pcm = read(start + at, span)?;
        if pcm.sample_count() != span * channels || pcm.channels() as usize != channels ||
           pcm.rate() != rate || pcm.format_name() != format { return Err("analysis source format changed"); }
        for i in 0..span {
            let mut row = [0; 2];
            for c in 0..channels { row[c] = pcm.sample_q20(i * channels + c); }
            scan.push(&row);
            if let Some(p) = &mut programme { p.push(&row); }
        }
        at += span;
    }
    if let Some(p) = &mut programme {
        if p.needs_peak_replay() {
            // Exceptionally hot Float32 artifacts need the former exact
            // global shift. Revisit only true peak, not summary or K weighting.
            p.begin_peak_replay();
            let mut at = 0;
            while at < count {
                ticket.check()?;
                let span = (count - at).min(ANALYSIS_BLOCK_FRAMES);
                let pcm = read(start + at, span)?;
                if pcm.sample_count() != span * channels || pcm.channels() as usize != channels ||
                   pcm.rate() != rate || pcm.format_name() != format { return Err("analysis source format changed"); }
                for i in 0..span {
                    let mut row = [0; 2];
                    for c in 0..channels { row[c] = pcm.sample_q20(i * channels + c); }
                    p.push_peak_replay(&row)?;
                }
                at += span;
            }
        }
    }
    ticket.check()?;
    let response = meter_report(programme.map(|p| p.finish()));
    match scan.finish()? {
        analysis::Scanned::Pcm16(summary) => report_pcm16(summary, start, response),
        analysis::Scanned::Wide(summary) => report_wide(summary, rate, format, start, response),
    }
}

fn analysis_window(range: Option<(usize, usize)>, frames: usize, rate: u32, channels: u16,
                   pitch: bool) -> Result<(usize, usize), &'static str> {
    if pitch {
        let limit = crate::sample_root_view::source_frame_limit(rate);
        match range {
            None => return Ok((0, frames.min(limit))),
            Some((_, count)) if count > limit => return Err("sample pitch window exceeds 1.4 seconds of source audio"),
            _ => {}
        }
    }
    source_window(range, frames, rate, channels, None)
}


fn analyze(dir: &Path, name: &str, args: &Json, ticket: &Ticket, artifact: bool) -> Result<String, &'static str> {
    let pitch = if let Some(data) = args.get("pitch") {
        if args.get("bins").is_some() || args.get("rail_limit").is_some() || args.get("meters").is_some() {
            return Err("sample pitch cannot be combined with waveform or meter options");
        }
        Some(crate::sample_root_view::Request::parse(data)?)
    } else { None };
    let bins = integer_option(args, "bins", 32, 64)?;
    let rail_limit = integer_option(args, "rail_limit", 8, 32)?;
    let meters = match args.get("meters") {
        None => false,
        Some(Json::Bool(value)) => *value,
        _ => return Err("meters must be boolean"),
    };
    let range = match (args.get("start_frame"), args.get("frame_count")) {
        (None, None) => None,
        (Some(_), Some(_)) => {
            let start = args.frame("start_frame").ok_or("start_frame must be a non-negative integer")?;
            let count = args.frame("frame_count").ok_or("frame_count must be a positive integer")?;
            Some((start, count))
        }
        _ => return Err("provide both start_frame and frame_count, or neither"),
    };

    ticket.check()?;
    let (mut file, length) = open_audio_source(dir, name, artifact)?;
    let version = crate::stream::version(&file)?;
    if flac_name(name) {
        let layout = read_flac_layout(&mut file, length)?;
        let (start, count) = analysis_window(range, layout.frames, layout.rate, layout.channels, pitch.is_some())?;
        if start > layout.frames || count > layout.frames - start { return Err("window outside FLAC frame range"); }
        let mut budget = crate::stream::READ_BYTES;
        let mut work = flac::STREAM_WORK;
        let read_at = |budget: &mut usize, file: &mut std::fs::File, offset: usize, bytes: &mut [u8]| {
            if bytes.len() > *budget { return Err("analysis exceeds compressed audio read budget"); }
            *budget -= bytes.len();
            read_flac_at(file, offset, bytes)
        };
        let check = || ticket.check();
        let index = flac::Index::build(&layout, length, &mut work, &check,
            |offset, bytes| read_at(&mut budget, &mut file, offset, bytes))?;
        let mut cache = flac::Cache::new();
        let format = master::format_name(&layout.format());
        // One indexed read/descriptor for both analysis modes. FLAC index
        // validation still walks the entire bitstream and CRCs first.
        let mut visit = |first, span| {
            if crate::stream::version(&file)? != version { return Err("audio source changed during analysis"); }
            index.window(&layout, length, 0, first, span, &mut cache, &mut work, &check,
                |offset, bytes| read_at(&mut budget, &mut file, offset, bytes))
        };
        let result = if let Some(request) = &pitch {
            request.report(&visit(start, count)?, start, &check)?
        } else {
            scan_analyze(layout.rate, layout.channels, format, start, count, bins, rail_limit, meters, ticket, visit)?
        };
        if crate::stream::version(&file)? != version { return Err("audio source changed during analysis"); }
        return Ok(result);
    }
    // Account for physical input bytes and a possible exact replay of the
    // selected Float32 programme. The open check owns the container limit.
    let mut io = length.checked_mul(2).and_then(|n| n.checked_add(MAX_REQUEST)).ok_or("analysis input byte size overflow")?;
    let layout = read_layout(&mut file, length, &mut io)?;
    let (start, count) = analysis_window(range, layout.frames(), layout.rate, layout.channels, pitch.is_some())?;
    if start > layout.frames() || count > layout.frames() - start { return Err("window outside WAV frame range"); }
    let format = master::format_name(&layout.format);
    let result = if let Some(request) = &pitch {
        let clip = read_clip(&mut file, &layout, start, count, &mut io, MAX_RESIDENT_DECODED, true)?;
        request.report(&clip, start, &|| ticket.check())?
    } else {
        scan_analyze(layout.rate, layout.channels, format, start, count, bins, rail_limit, meters, ticket, |first, span| {
            if crate::stream::version(&file)? != version { return Err("audio source changed during analysis"); }
            read_clip(&mut file, &layout, first, span, &mut io, ANALYSIS_BLOCK_FRAMES * 16, true)
        })?
    };
    if crate::stream::version(&file)? != version { return Err("audio source changed during analysis"); }
    Ok(result)
}


fn analyze_selection(assets: &Path, outputs: &Path, args: &Json, ticket: &Ticket) -> Result<String, &'static str> {
    match (args.get("asset"), args.get("artifact")) {
        (Some(a), None) => analyze(assets, a.string().ok_or("expected an asset name")?, args, ticket, false),
        (None, Some(a)) => {
            let name = artifact_name(a.string().ok_or("expected an artifact handle")?)?;
            analyze(outputs, &name, args, ticket, true)
        }
        _ => Err("provide exactly one of asset or artifact"),
    }
}

const UNITY_GAIN: u64 = 32768;

fn match_gain(louder: u64, quieter: u64) -> u64 {
    // Floor sqrt(quiet/loud) on a Q15 grid using only integer arithmetic.
    // Split the multiply so the energy comparison fits into u64.
    let denom = UNITY_GAIN * UNITY_GAIN;
    let quotient = louder / denom;
    let remainder = louder % denom;
    let mut low = 0;
    let mut high = UNITY_GAIN;
    while low < high {
        let mid = (low + high + 1) / 2;
        let squared = mid * mid;
        let scaled_whole = quotient * squared + remainder * squared / denom;
        let scaled_fraction = remainder * squared % denom;
        if scaled_whole < quieter || (scaled_whole == quieter && scaled_fraction == 0) {
            low = mid;
        } else {
            high = mid - 1;
        }
    }
    low
}

fn attenuate(clip: &mut audio::Audio, gain: u64) {
    if gain == UNITY_GAIN { return; }
    let half = UNITY_GAIN as i64 / 2;
    for sample in &mut clip.samples {
        let scaled = *sample as i64 * gain as i64;
        *sample = ((if scaled < 0 { scaled - half } else { scaled + half }) / UNITY_GAIN as i64) as i16;
    }
}


fn compare(outputs: &Path, args: &Json) -> Result<String, &'static str> {
    let a_name = artifact_name(args.field("a").ok_or("expected artifact handle a")?)?;
    let b_name = artifact_name(args.field("b").ok_or("expected artifact handle b")?)?;
    let start = args.frame("start_frame").ok_or("start_frame must be a non-negative integer")?;
    let b_start = match args.get("b_start_frame") {
        None => start,
        Some(_) => args.frame("b_start_frame").ok_or("b_start_frame must be a non-negative integer")?,
    };
    let count = args.frame("frame_count").ok_or("frame_count must be a positive integer")?;
    let match_rms = match args.get("match_rms") {
        None => false,
        Some(Json::Bool(value)) => *value,
        _ => return Err("match_rms must be boolean"),
    };
    let as_artifact = artifact_delivery(args)?;
    let mut raw_budget = MAX_INPUT;
    let mut flac_work = 0; // Compare resolves WAV artifacts only.
    let (a_source, _) = read_source(outputs, &a_name, Some((start, count)),
        &mut raw_budget, MAX_RESIDENT_DECODED, &mut flac_work, true, true, Some(as_artifact))?;
    let (b_source, _) = read_source(outputs, &b_name, Some((b_start, count)),
        &mut raw_budget, MAX_RESIDENT_DECODED - a_source.resident_bytes(), &mut flac_work, true, true, Some(as_artifact))?;
    if a_source.rate() != b_source.rate() || a_source.channels() != b_source.channels() {
        return Err("comparison requires matching sample rates and channel counts");
    }
    let format_a = a_source.format_name();
    let format_b = b_source.format_name();
    let shift = master::preview_shift(&a_source).max(master::preview_shift(&b_source));
    let mut a = master::preview_pcm16(a_source, shift);
    let mut b = master::preview_pcm16(b_source, shift);
    let derivative = if format_a == "pcm16" && format_b == "pcm16" { String::new() }
        else { format!(",\"source_formats\":[{},{}],\"audition_shift\":{},\"source_energy_basis\":\"audition_pcm16\"",
            quoted(format_a), quoted(format_b), shift) };
    let energy_a = audio::inspect(&a).sum_squares;
    let energy_b = audio::inspect(&b).sum_squares;
    let mut gain_a = UNITY_GAIN;
    let mut gain_b = UNITY_GAIN;
    let matching = if !match_rms { "off" }
        else if energy_a == 0 || energy_b == 0 { "silent_input" }
        else {
            if energy_a > energy_b { gain_a = match_gain(energy_a, energy_b); }
            if energy_b > energy_a { gain_b = match_gain(energy_b, energy_a); }
            "rms"
        };
    attenuate(&mut a, gain_a);
    attenuate(&mut b, gain_b);
    let audition_files = if as_artifact {
        let (a_file, a_handle) = store_audition(outputs, &a)?;
        let (b_file, b_handle) = match store_audition(outputs, &b) {
            Ok(wav) => wav,
            Err(reason) => {
                // Neither handle has been returned; avoid leaving half a pair behind.
                let _ = std::fs::remove_file(outputs.join(a_file.as_str()).as_path());
                return Err(reason);
            }
        };
        format!(",\"mime_type\":\"audio/wav\",\"auditions\":[{{\"artifact\":{},\"handle\":{}}},{{\"artifact\":{},\"handle\":{}}}]",
            quoted(&a_file), quoted(&a_handle), quoted(&b_file), quoted(&b_handle))
    } else {
        String::new()
    };
    // The two audio blocks always follow metadata in A, B order. The supplied
    // handles are not echoed so a playback client can hide the assignment.
    let b_offset = if b_start == start { String::new() } else { format!(",\"b_start_frame\":{}", b_start) };
    let info = format!("{{\"start_frame\":{}{},\"frame_count\":{},\"rate\":{},\"channels\":{},\"matching\":{},\"gain_q15\":[{},{}],\"source_energy\":[{},{}]{}{}}}",
        start, b_offset, count, a.sample_rate, a.channels, quoted(matching), gain_a, gain_b, energy_a, energy_b, derivative, audition_files);
    if as_artifact {
        return Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"A and B WAV windows saved. See structuredContent for handles in order.\"}}],\"structuredContent\":{},\"isError\":false}}", info));
    }
    Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":{}}},{},{}],\"structuredContent\":{},\"isError\":false}}",
        quoted(&info), audio_block(&a), audio_block(&b), info))
}

fn frame(line: &[u8]) -> Result<Json, String> {
    let parse_error = || error("null", -32700, "Parse error");
    let s = core::str::from_utf8(line).map_err(|_| parse_error())?;
    let mut parser = Parser { s, i: 0, values: 0, note_values: 0 };
    let req = parser.value(0,JsonScope::Rpc).map_err(|_| parse_error())?;
    if parser.values + parser.note_values > MAX_JSON_VALUES && !is_rpc_structural_patch(&req) {
        return Err(parse_error());
    }
    parser.skip();
    if parser.i != s.len() { return Err(parse_error()); }
    if req.field("jsonrpc") != Some("2.0") || req.field("method").is_none() {
        return Err(error("null", -32600, "Invalid request"));
    }
    Ok(req)
}

fn request_id(value: &Json) -> Option<String> {
    match value {
        Json::String(v) if v.len() <= 256 => Some(quoted(v)),
        Json::Number(v) if v.len() <= 32 && v.as_bytes().iter().all(|b| b.is_ascii_digit() || *b == b'-') =>
            Some(if v.as_str() == "-0" { "0".to_string() } else { v.to_string() }),
        _ => None,
    }
}

// Bounded, read-only asset work uses the existing metadata lane. Full
// audio/archive gets and operations that can publish stay exclusive.
fn library_metadata(args: &Json) -> bool {
    match args.field("action") {
        Some("list" | "read_events") => true,
        Some("get") => args.field("name").map_or(false, |name| {
            matches!(crate::library::kind(name),
                Ok("instrument" | "effect" | "pattern" | "recipe" | "notes"))
        }),
        Some(action) => crate::archive::read_only(action),
        None => false,
    }
}

fn classify(req: &Json) -> Class {
    let Some(params) = req.get("params") else { return Class::Metadata; };
    match params.field("name") {
        Some("nora_library") if params.get("arguments").map_or(false, crate::library::pattern_write) => Class::PatternWrite,
        // Reuse planning can compare complete existing recordings. It keeps its read-only
        // archive and cancellation rules, but does not occupy the small metadata lane.
        Some("nora_library") if params.get("arguments").map_or(false, |args| {
            args.field("action") == Some("archive_inspect") && args.get("members").is_some()
        }) => Class::Render,
        Some("nora_library") if params.get("arguments").map_or(false, library_metadata) => Class::Metadata,
        Some("nora_preflight" | "nora_spec" | "nora_assets") => Class::Metadata,
        Some("nora_inspect") if params.get("arguments").and_then(|a| a.get("artifact")).is_none() => Class::Metadata,
        Some("nora_eval") if params.get("arguments").and_then(|a| a.get("output")).is_some() => Class::Named,
        Some("nora_eval" | "nora_batch" | "nora_sweep" | "nora_analyze" | "nora_diagnose") => Class::Render,
        _ => Class::Barrier,
    }
}

// Pure routing contract, invoked by the existing native selftest only.
pub(crate) fn selftest_archive_queue_classes() -> Result<(), &'static str> {
    let cases = [
        (r#"{"action":"archive_inspect","name":"Study.norp","members":["Hit.wav"],"limit":1}"#, Class::Render),
        (r#"{"action":"archive_inspect","name":"Study.norp"}"#, Class::Metadata),
        (r#"{"action":"archive_inspect","name":"Study.norp","member":"Hit.wav"}"#, Class::Metadata),
        (r#"{"action":"archive_members","name":"Study.norp","limit":1}"#, Class::Metadata),
        (r#"{"action":"archive_get_notes","name":"Study.norp"}"#, Class::Metadata),
        (r#"{"action":"list","kind":"pack","limit":1}"#, Class::Metadata),
        (r#"{"action":"archive_import","name":"Study.norp","members":["Hit.wav"],"revision":"0123456789abcdef"}"#, Class::Barrier),
        (r#"{"action":"archive_import","name":"Study.norp"}"#, Class::Barrier),
        (r#"{"action":"archive_retire","name":"Study.norp","revision":"0123456789abcdef"}"#, Class::Barrier),
        (r#"{"action":"patch_events","name":"Beat.norn","revision":"0123456789abcdef","edits":[{"index":0,"velocity":88}]}"#, Class::PatternWrite),
    ];
    for (arguments, expected) in cases {
        let mut request = String::from(r#"{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"nora_library","arguments":"#);
        request.push_str(arguments);
        request.push_str("}}");
        let input = frame(request.as_bytes()).map_err(|_| "archive queue selftest request failed to parse")?;
        if classify(&input) != expected { return Err("archive queue selftest class mismatch"); }
    }
    Ok(())
}


fn enqueue(q: &Queue, line: &[u8], initialized: &mut bool) -> String {
    let req = match frame(line) { Ok(v) => v, Err(e) => return e };
    let method = req.field("method").unwrap_or("");
    let id = match req.get("id") {
        None => {
            if *initialized && method == "notifications/cancelled" {
                if let Some(target) = req.get("params").and_then(|p| p.get("requestId")).and_then(request_id) {
                    q.cancel(&target);
                }
            }
            return String::new();
        },
        Some(value) => match request_id(value) {
            Some(v) => v,
            None => return error("null", -32600, "Invalid request id"),
        },
    };
    if method == "initialize" {
        let version = match req.get("params").and_then(|p| p.field("protocolVersion")) {
            Some("2025-06-18") => "2025-06-18",
            Some(_) => PROTOCOL,
            None => return error(&id, -32602, "Expected protocolVersion"),
        };
        *initialized = true;
        return response(&id, &format!("{{\"protocolVersion\":{},\"capabilities\":{{\"tools\":{{}}}},\"serverInfo\":{{\"name\":\"nora\",\"version\":\"0.1.0-dev\"}}}}", quoted(version)));
    }
    if method == "ping" { return response(&id, "{}"); }
    if !*initialized { return error(&id, -32002, "Initialize first"); }
    if method == "tools/list" { return response(&id, &tools_list()); }
    if method != "tools/call" { return error(&id, -32601, "Method not found"); }
    match q.submit(&id, line, classify(&req)) {
        Submit::Busy => error(&id, -32000, "Nora queue is full; retry after current requests finish"),
        // JSON-RPC forbids overlapping calls with the same id. Do not emit
        // another reply that could be mistaken for the accepted request.
        Submit::Accepted | Submit::Duplicate => String::new(),
    }
}

fn eval_parameter_error(args: &Json) -> Option<&'static str> {
    if args.get("recipe_file").is_none() && args.field("recipe").is_none() {
        Some("Expected recipe")
    } else if args.get("output").is_some() && args.field("output").is_none() {
        Some("Expected output string")
    } else { None }
}


fn evaluate_selection(assets: &Path, outputs: &Path, args: &Json, ticket: &Ticket) -> Result<String, &'static str> {
    ticket.check().and_then(|_| render_options(args)).and_then(|options| {
        with_recipe_source(assets, args, |src| {
            if let Some(stems) = args.get("stems") {
                if args.get("output").is_some() || args.get("reel").is_some() {
                    return Err("stems cannot be combined with output or reel");
                }
                evaluate_stems(assets, outputs, src, stems, &options, ticket)
            } else {
                evaluate(assets, outputs, src, args.field("output"), &options, args.get("reel"), ticket)
            }
        })
    })
}


fn execute(assets: &Path, outputs: &Path, writable: bool, job: &mcp_queue::Job) -> String {
    let req = match frame(&job.line) { Ok(v) => v, Err(e) => return e };
    let id = &job.id;
    let ticket = &job.ticket;
    let params = match req.get("params") { Some(p) => p, None => return error(id,-32602,"Expected tool parameters") };
    let empty = Json::Object(Vec::new());
    let args = params.get("arguments").unwrap_or(&empty);
    // Ordinary mutations remain atomic when claimed. Bounded streamed
    // writes can be cancelled until their actual publication point.
    let defer_file=params.field("name")==Some("nora_library") && crate::library::cancellable_instrument_file(args);
    let defer_audio=params.field("name")==Some("nora_library") && crate::library::cancellable_audio(args);
    let defer_archive=params.field("name")==Some("nora_library") && crate::archive::cancellable_write(args);
    if !defer_file && !defer_audio && !defer_archive && matches!(classify(&req), Class::Barrier | Class::PatternWrite) && ticket.commit().is_err() { return String::new(); }
    let r = match params.field("name") {
        Some("nora_spec") if args.only(&[]) => Ok(text(&format!("{}\nMCP: input paths are asset basenames under the configured root. Omit output for a unique render. Use the returned handle as artifact in nora_inspect or nora_preview. Inline preview limit: 192000 PCM bytes; file auditions up to four seconds per clip.\n", cli::SPEC), false)),
        Some("nora_inspect") if args.only(&["asset", "artifact", "offset", "limit", "revision"]) => {
            inspect_selection(assets, outputs, args)
        },
        Some("nora_eval") if args.only(EVAL_FIELDS) => {
            if let Some(reason) = eval_parameter_error(args) { return error(&id, -32602, reason); }
            evaluate_selection(assets, outputs, args, ticket)
        },
        Some("nora_preview") if args.only(PREVIEW_FIELDS) => {
            preview_selection(assets, outputs, args)
        },
        Some("nora_compare") if args.only(&["a", "b", "start_frame", "b_start_frame", "frame_count", "match_rms", "delivery"]) => {
            compare(outputs, args)
        },
        Some("nora_batch") if args.only(&["recipes", "format", "channels"]) => batch(assets, outputs, args, ticket),
        Some("nora_assets") if args.only(&["after", "limit", "kind"]) => asset_page(assets, args),
        Some("nora_library") => {
            let mut diagnostic=None;
            match crate::library::run(assets, outputs, writable, args, Some(ticket),Some(&mut diagnostic)) {
                Ok(data) => {
                    if args.field("action").map_or(false, crate::archive::action) {
                        Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"Archive result in structuredContent.\"}}],\"structuredContent\":{},\"isError\":false}}", data))
                    } else if matches!(args.field("action"), Some("read_events" | "patch_events" | "transform_events")) {
                        Ok(format!("{{\"content\":[{{\"type\":\"text\",\"text\":\"Pattern events. See structuredContent.\"}}],\"structuredContent\":{},\"isError\":false}}", data))
                    } else { Ok(report(&data)) }
                },
                Err(reason) => match diagnostic.as_ref() {
                    Some(error) => Ok(preflight_error(error)),
                    None => Err(reason),
                },
            }
        },
        Some("nora_output_status") if args.only(&[]) => output_status(outputs),
        Some("nora_preflight") if args.only(&["recipe", "recipe_file", "format", "channels", "stems"]) => {
            if args.get("recipe_file").is_none() && args.field("recipe").is_none() {
                Err("expected a preflight recipe")
            } else {
                with_recipe_source(assets,args,|source|preflight(assets,args,source,ticket))
            }
        },
        Some("nora_sweep") if args.only(&["recipe", "vary", "variants", "format", "channels"]) => sweep(assets, outputs, args, ticket),
        Some("nora_diagnose") if args.only(diagnose::FIELDS) => diagnose::run(assets, args, ticket),
        Some("nora_analyze") if args.only(ANALYZE_FIELDS) => {
            analyze_selection(assets, outputs, args, ticket)
        },
        _ => return error(&id, -32602, "Unknown tool or invalid arguments"),
    };
    match r {
        Ok(v) => response(&id, &v),
        Err(e) => response(&id, &text(e, true)),
    }
}

pub(crate) enum LocalOperation { Library, Stems, Meters, Preview }

// Runs one scoped media operation with the same parser, planner/decoder,
// publication and output reports as MCP, but without a protocol or worker queue.

fn local_media(assets: &Path, outputs: &Path, operation: LocalOperation, args: &Json) -> Result<String, &'static str> {
    let ticket = Ticket::new();
    match operation {
        LocalOperation::Stems if args.only(EVAL_FIELDS) => {
            if args.get("stems").is_none() { return Err("expected selected stems"); }
            if let Some(reason) = eval_parameter_error(args) { return Err(reason); }
            evaluate_selection(assets, outputs, args, &ticket)
        }
        LocalOperation::Meters if args.only(ANALYZE_FIELDS) => {
            if !matches!(args.get("meters"), Some(Json::Bool(true))) { return Err("expected meters:true"); }
            analyze_selection(assets, outputs, args, &ticket)
        }
        LocalOperation::Preview if args.only(PREVIEW_FIELDS) => preview_selection(assets, outputs, args),
        _ => Err("unknown or invalid media arguments"),
    }
}


pub fn run(assets: &str, outputs: &str, writable: bool, command: Option<(LocalOperation, &str)>) -> Result<(), &'static str> {
    let _=crate::render_budget::job_limit()?;
    // Roots are selected by the host, not by MCP callers. Deploy them as
    // trusted directories, not shared writable directories for other users.
    let assets = std::fs::canonicalize(assets).map_err(|_| "invalid asset root")?;
    let outputs = std::fs::canonicalize(outputs).map_err(|_| "invalid output root")?;
    let assets = assets.as_path();
    let outputs = outputs.as_path();
    let asset_meta = std::fs::metadata(assets).map_err(|_| "invalid asset root")?;
    let output_meta = std::fs::metadata(outputs).map_err(|_| "invalid output root")?;
    if !asset_meta.file_type().is_dir() || !output_meta.file_type().is_dir()
        || assets.starts_with(outputs) || outputs.starts_with(assets) {
        return Err("asset and output roots must be distinct non-nested directories");
    }
    if let Some((operation, s)) = command {
        if s.len() > MAX_REQUEST { return Err("request exceeds framing limit"); }
        let library = matches!(&operation, LocalOperation::Library);
        let invalid = if library { "invalid library JSON" } else { "invalid media JSON" };
        let scope = if library { JsonScope::Library } else { JsonScope::Ordinary };
        let mut parser = Parser { s, i: 0, values: 0, note_values: 0 };
        let args = parser.value(0,scope).map_err(|_| invalid)?;
        if parser.values + parser.note_values > MAX_JSON_VALUES
            && !(library && is_structural_patch(&args)) {
            return Err(invalid);
        }
        parser.skip();
        if parser.i != s.len() {
            return Err(if library { "extra data after library JSON" } else { "extra data after media JSON" });
        }
        if library {
            let json = crate::library::run(assets, outputs, writable, &args, None,None)?;
            return writeln!(std::io::stdout(), "{}", json).map_err(|_| "library stdout failed");
        }
        let json = local_media(assets, outputs, operation, &args)?;
        return writeln!(std::io::stdout(), "{}", json).map_err(|_| "media stdout failed");
    }
    serve(assets, outputs, writable)
}


// MCP is the only CLI mode with a two-way, long-lived transport. Do not
// buffer its output in Stdout's LineWriter: an interrupted/nonblocking
// partial write must have exactly one owner and never be retried wholesale.
// A stalled consumer gets five seconds without any byte of progress, not
// a deadline for the entire response. A healthy slow reader is still legal.
mod stdio_transport {
    use std::fs::File;
    use std::io::{self, Read, Write};
    use std::os::fd::{AsFd, AsRawFd, BorrowedFd, RawFd};
    use std::time::{Duration, Instant};

    const INTERVAL_MS: i32 = 200;
    const STALL: Duration = Duration::from_secs(5);
    // These POSIX ABI values are shared by the Linux x86_64 and Darwin
    // architectures already admitted by file_open::read_flags; other
    // architectures fail before creating or changing any descriptor.
    const F_GETFL: i32 = 3;
    const F_SETFL: i32 = 4;
    const POLLIN: i16 = 0x01;
    const POLLOUT: i16 = 0x04;
    const POLLERR: i16 = 0x08;
    const POLLHUP: i16 = 0x10;
    const POLLNVAL: i16 = 0x20;
    const BAD: i16 = POLLERR | POLLHUP | POLLNVAL;
    #[cfg(target_os="linux")]
    type PollCount = usize;
    #[cfg(not(target_os="linux"))]
    type PollCount = u32;

    #[repr(C)]
    struct PollFd { fd: RawFd, events: i16, revents: i16 }
    unsafe extern "C" {
        fn fcntl(fd: RawFd, cmd: i32, ...) -> i32;
        fn poll(fds: *mut PollFd, count: PollCount, timeout: i32) -> i32;
    }

    fn poll_fd(fd: RawFd, events: i16, ms: i32) -> io::Result<i16> {
        let mut item = PollFd { fd, events, revents: 0 };
        // SAFETY: exactly one initialized repr(C) pollfd for the supported
        // ABI; poll borrows it only for the call. The owning File lives
        // throughout. A signal can interrupt the wait without consuming IO.
        let n = unsafe { poll(&mut item, 1, ms) };
        if n >= 0 { return Ok(item.revents); }
        let err = io::Error::last_os_error();
        if err.kind() == io::ErrorKind::Interrupted { Ok(0) } else { Err(err) }
    }

    fn broken() -> io::Error { io::Error::new(io::ErrorKind::BrokenPipe, "MCP pipe closed") }
    fn stalled() -> io::Error { io::Error::new(io::ErrorKind::TimedOut, "MCP output made no progress") }

    pub(super) struct Pipe { file: File, nonblock: i32, changed: bool }
    impl Pipe {
        fn new(source: BorrowedFd<'_>) -> io::Result<Self> {
            let nonblock = crate::file_open::read_flags(true)
                .map_err(|err| io::Error::new(io::ErrorKind::Unsupported, err))?;
            let file = File::from(source.try_clone_to_owned()?);
            let fd = file.as_raw_fd();
            // SAFETY: fcntl takes a live owned descriptor and command with
            // no extra argument (GETFL) or one promoted int (SETFL). This
            // changes only the dedicated MCP endpoint's status flags.
            let flags = unsafe { fcntl(fd, F_GETFL) };
            if flags < 0 { return Err(io::Error::last_os_error()); }
            let changed = flags & nonblock == 0;
            if changed && unsafe { fcntl(fd, F_SETFL, flags | nonblock) } < 0 {
                return Err(io::Error::last_os_error());
            }
            Ok(Self { file, nonblock, changed })
        }
        pub(super) fn input() -> io::Result<Self> { Self::new(io::stdin().as_fd()) }
        pub(super) fn output() -> io::Result<Self> { Self::new(io::stdout().as_fd()) }

        // Keep the main ingress reader interruptible after an output failure,
        // without closing its descriptor from another thread or altering EOF.
        pub(super) fn read_ready(&mut self, buf: &mut [u8]) -> io::Result<Option<usize>> {
            let flags = poll_fd(self.file.as_raw_fd(), POLLIN, INTERVAL_MS)?;
            if flags & (POLLERR | POLLNVAL) != 0 { return Err(broken()); }
            if flags & (POLLIN | POLLHUP) == 0 { return Ok(None); }
            match self.file.read(buf) {
                Ok(n) => Ok(Some(n)),
                Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted) => Ok(None),
                Err(e) => Err(e),
            }
        }

        // Probe readiness without writing a heartbeat. Darwin reports a
        // closed pipe write end only when POLLOUT or POLLHUP is requested.
        // The caller polls at idle intervals, never spinning on writability.
        pub(super) fn probe(&mut self) -> io::Result<()> {
            if poll_fd(self.file.as_raw_fd(), POLLOUT, 0)? & BAD != 0 { return Err(broken()); }
            Ok(())
        }
    }

    impl Write for Pipe {
        fn write(&mut self, data: &[u8]) -> io::Result<usize> {
            if data.is_empty() { return Ok(0); }
            let deadline = Instant::now() + STALL;
            loop {
                match self.file.write(data) {
                    // write_all invokes us again only for the remaining
                    // bytes. Real progress renews the stall allowance.
                    Ok(n) => return Ok(n),
                    Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted) => {},
                    Err(e) => return Err(e),
                }
                let left = deadline.saturating_duration_since(Instant::now());
                if left.is_zero() { return Err(stalled()); }
                let ms = (left.as_millis().min(STALL.as_millis()) as i32).max(1);
                let flags = poll_fd(self.file.as_raw_fd(), POLLOUT, ms)?;
                if flags & BAD != 0 { return Err(broken()); }
            }
        }
        fn flush(&mut self) -> io::Result<()> { self.file.flush() }
    }
    impl Drop for Pipe {
        fn drop(&mut self) {
            if self.changed {
                // Restore only the status bit we added, not unrelated flags.
                // SAFETY: same live owned descriptor and commands as new().
                let fd = self.file.as_raw_fd();
                let flags = unsafe { fcntl(fd, F_GETFL) };
                if flags >= 0 { let _ = unsafe { fcntl(fd, F_SETFL, flags & !self.nonblock) }; }
            }
        }
    }
}

fn read_frames(queue: &Queue, writer: &mpsc::SyncSender<String>,
    stdin: &mut stdio_transport::Pipe) -> Result<(), &'static str> {
    let mut bytes = Vec::new();
    let mut chunk = [0u8; 4096];
    let mut initialized = false;
    let mut over = false;
    loop {
        if queue.transport_failed() { return Err("MCP transport failed"); }
        let Some(n) = stdin.read_ready(&mut chunk).map_err(|_| "MCP stdin failed")? else { continue; };
        if n == 0 { return Ok(()); }
        for b in &chunk[..n] {
            if *b == b'\n' {
                let reply = if over { error("null", -32700, "Request exceeds framing limit") }
                    else { enqueue(queue, &bytes, &mut initialized) };
                mcp_queue::respond(queue, writer, reply)?;
                bytes.clear(); over = false;
            } else if bytes.len() < MAX_REQUEST && !over {
                bytes.push(*b);
            } else {
                over = true;
            }
        }
    }
}


fn run_worker(queue: &Queue, writer: &mpsc::SyncSender<String>, assets: &Path, outputs: &Path,
    writable: bool, metadata: bool,
) {
    while let Some(job) = queue.take(metadata) {
        if job.ticket.check().is_ok() {
            let reply = execute(assets, outputs, writable, &job);
            if job.ticket.commit().is_ok() { let _ = mcp_queue::respond(queue, writer, reply); }
        }
        queue.finish(&job);
    }
}


fn serve(assets: &Path, outputs: &Path, writable: bool) -> Result<(), &'static str> {
    let mut stdin = stdio_transport::Pipe::input().map_err(|_| "MCP stdin setup failed")?;
    let mut stdout = stdio_transport::Pipe::output().map_err(|_| "MCP stdout setup failed")?;
    let queue = Queue::new();
    // One control worker and at most two render workers per stdio server.
    // A swarm host must cap the total number of servers as well.
    let render_workers = std::thread::available_parallelism().map_or(1, |n| n.get()).min(2);
    std::thread::scope(|scope| {
        let (sender, receiver) = mpsc::sync_channel::<String>(mcp_queue::RESPONSE_QUEUE);
        let q = &queue;
        let write = scope.spawn(move || {
            loop {
                match receiver.recv_timeout(std::time::Duration::from_millis(200)) {
                    Ok(reply) => {
                        if stdout.write_all(reply.as_bytes()).and_then(|_| stdout.flush()).is_ok() {
                            continue;
                        }
                    },
                    Err(mpsc::RecvTimeoutError::Disconnected) => break,
                    Err(mpsc::RecvTimeoutError::Timeout) => {
                        if stdout.probe().is_ok() { continue; }
                    },
                }
                // Stop admission and cancel reversible work, but do not
                // replay or revoke committed work on a lost reply.
                q.close(true);
                return Err("MCP stdout failed");
            }
            Ok(())
        });
        for worker in 0..=render_workers {
            let sender = sender.clone();
            let metadata = worker == 0;
            scope.spawn(move || run_worker(q, &sender, assets, outputs, writable, metadata));
        }
        let result = read_frames(q, &sender, &mut stdin);
        q.close(result.is_err());
        drop(sender);
        let written = write.join().map_err(|_| "MCP response writer failed")?;
        // A full response queue can fail after clean request EOF. Do not
        // claim a successful session when the old queue discarded replies.
        result.and(written).and_then(|_| if q.transport_failed() {
            Err("MCP response was not fully delivered")
        } else { Ok(()) })
    })
}
