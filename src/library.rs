// Nora's flat library is the same directory the renderer already reads.
// Host-selected, trusted roots only; agent requests contain basenames, not paths.
// A pack is frozen data, not a live link to editable source files.
use crate::{file_open, flac, instrument, master, preset};
use crate::mcp::{Json, quoted};
use crate::pattern_transform::{self, Op, Direction, Selection};
use crate::mcp_queue::Ticket;
use std::io::{Read, Seek, SeekFrom, Write};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::Path;

const TEXT: usize = 32 * 1024;
const AUDIO: usize = 16 * 1024 * 1024;
const PACK: usize = 48 * 1024 * 1024;
const MEMBERS: usize = 128;
const MAX_SCAN: usize = 16384;
const HEADER: &[u8] = b"NORA-PACK-1\n";
type Check<T> = Result<T, &'static str>;

// Noncryptographic content revision. No claim of authenticity or trust:
// validate codec, declarations and all dependencies regardless of checksum.
const CONTENT_INIT: u64 = 14695981039346656037u64;

pub(crate) fn digest_more(mut hash: u64, data: &[u8]) -> u64 {
    for b in data { hash = (hash ^ *b as u64).wrapping_mul(1099511628211); }
    hash
}
fn digest(data: &[u8]) -> u64 { digest_more(CONTENT_INIT,data) }

fn audio_cap(name: &str) -> usize { crate::mcp::audio_container_limit(name) }

pub(crate) fn kind(name: &str) -> Check<&'static str> {
    if file_open::instrument_name(name) { Ok("instrument") }
    else if preset::name(name) { Ok("effect") }
    else if file_open::source_name(name) { Ok("audio") }
    else if file_open::scoped_name(name, ".norn") { Ok("pattern") }
    else if file_open::scoped_name(name, ".nora") { Ok("recipe") }
    else if file_open::scoped_name(name, ".md") { Ok("notes") }
    else if file_open::scoped_name(name, ".norp") { Ok("pack") }
    else if file_open::scoped_name(name, ".norie") { Ok("project") }
    else { Err("expected a portable .nori, .nore, .norn, .nora, .wav, .flac, .norp, .norie or .md basename") }
}
pub(crate) fn limit(tag: &str) -> usize {
    match tag { "pack" => PACK, "audio" => AUDIO, "recipe" => 2 * TEXT, "instrument" => instrument::MAX_BYTES, _ => TEXT }
}

pub(crate) fn source(data: &[u8]) -> Check<&str> {
    let text = core::str::from_utf8(data).map_err(|_| "expected UTF-8 Nora source")?;
    if text.chars().any(|c| c.is_control() && !matches!(c, '\n'|'\r'|'\t')) { return Err("control in source"); }
    Ok(text)
}


pub(crate) fn read(root: &Path, name: &str, budget: usize) -> Check<Vec<u8>> {
    let cap = limit(kind(name)?).min(budget);
    let (file,bytes)=open_resource(root,name,cap,false)?;
    read_opened(file,bytes,cap)
}


fn open_resource(root: &Path, name: &str, cap: usize, artifact: bool) -> Check<(std::fs::File,u64)> {
    let path = root.join(name);
    let meta = std::fs::symlink_metadata(path.as_path()).map_err(|_| "missing library resource")?;
    let identity=audio_stamp(&meta,artifact)?;
    let file = std::fs::OpenOptions::new().read(true).custom_flags(file_open::read_flags(false)?)
        .open(path.as_path()).map_err(|_| "cannot open library resource")?;
    let info = file.metadata().map_err(|_| "cannot read library metadata")?;
    if audio_stamp(&info,artifact)?!=identity { return Err("resource changed before processing"); }
    if info.len()==0 || info.len()>cap as u64 { return Err("empty, linked or oversized library resource"); }
    if artifact { file_open::check_artifact_alias(root,name,&file,&info)?; }
    Ok((file,info.len()))
}

// Keep the admitted descriptor and its initial identity for a complete
// source read, or through the publication of an explicitly staged copy.

struct TextSnapshot { file: std::fs::File, bytes: u64, version: AudioStamp }


fn text_snapshot(root: &Path, name: &str, cap: usize) -> Check<TextSnapshot> {
    let (file,bytes)=open_resource(root,name,cap,false)?;
    let opened=file.metadata().map_err(|_| "cannot inspect opened source")?;
    let version=audio_stamp(&opened,false)?;
    if version[2]!=bytes { return Err("source changed before inspection"); }
    Ok(TextSnapshot { file,bytes,version })
}


fn text_still_current(root: &Path, name: &str, input: &mut TextSnapshot) -> Check<()> {
    let after=input.file.metadata().map_err(|_| "cannot recheck opened source")?;
    let path=std::fs::symlink_metadata(root.join(name).as_path()).map_err(|_| "source changed during inspection")?;
    if audio_stamp(&after,false)?!=input.version || audio_stamp(&path,false)?!=input.version ||
        input.file.stream_position().map_err(|_| "cannot recheck read extent")?!=input.bytes {
        return Err("source changed during inspection; start again");
    }
    Ok(())
}

// Decode a bounded source snapshot without allocating byte-sized JSON.
// Match the same revision used by replace/delete on the raw UTF-8 bytes.

pub(crate) fn read_versioned_source<T>(root: &Path, name: &str, cap: usize,
    read: impl FnOnce(&mut std::fs::File, &mut u64) -> Check<T>) -> Check<(T, usize, u64)> {
    let mut input=text_snapshot(root,name,cap)?;
    let mut revision=CONTENT_INIT;
    let value=read(&mut input.file,&mut revision)?;
    text_still_current(root,name,&mut input)?;
    Ok((value,input.bytes as usize,revision))
}


pub(crate) fn read_opened(file: std::fs::File, size: u64, cap: usize) -> Check<Vec<u8>> {
    if size == 0 || size > cap as u64 { return Err("empty, linked or oversized library resource"); }
    let mut data = Vec::with_capacity(size as usize);
    file.take(size + 1).read_to_end(&mut data).map_err(|_| "cannot read library resource")?;
    if data.len() as u64 != size { return Err("resource changed during read"); }
    Ok(data)
}

pub(crate) fn legacy_magic(prefix: &[u8]) -> bool { HEADER.starts_with(prefix) }


pub(crate) fn legacy_pack(name: &str, file: std::fs::File, size: u64, get: bool, prefix: &[u8]) -> Check<String> {
    if !legacy_magic(prefix) { return Err("not a Nora pack"); }
    describe(name,&read_opened(file,size,PACK)?,get)
}


fn resource_file(root: &Path, name: &str, readable: bool) -> Check<std::fs::File> {
    std::fs::OpenOptions::new().read(readable).write(true).create_new(true).mode(0o600)
        .open(root.join(name).as_path()).map_err(|_| "cannot stage resource")
}


fn write(root: &Path, name: &str, bytes: &[u8], durable: bool) -> Check<()> {
    let mut file=resource_file(root,name,false)?;
    file.write_all(bytes).map_err(|_| "cannot write complete resource")?;
    // Disposable validation files never become live. Only sync published data.
    if durable { file.sync_all().map_err(|_| "cannot sync resource")?; }
    Ok(())
}


fn list(root: &Path, args: &Json, ticket: Option<&Ticket>) -> Check<String> {
    if !args.only(&["action", "after", "limit", "kind", "q", "retired"]) { return Err("unexpected list option"); }
    let query = args.field("q").unwrap_or("").to_ascii_lowercase();
    if query.len() > 96 { return Err("query exceeds 96 bytes"); }
    let filter = args.field("kind").unwrap_or("all");
    if !matches!(filter, "all"|"audio"|"instrument"|"effect"|"pattern"|"recipe"|"pack"|"project"|"notes") { return Err("unknown kind"); }
    let retired=match args.get("retired") {
        None => false,
        Some(Json::Bool(v)) => *v,
        _ => return Err("retired listing requires true or false"),
    };
    if retired && !matches!(filter,"all"|"pack"|"project") {
        return Err("retired listing is only for pack or project resources");
    }
    let after = args.field("after").unwrap_or("");
    if !after.is_empty() {
        let k=kind(after)?;
        if retired && !matches!(k,"pack"|"project") { return Err("retired cursor must be an archive basename"); }
    }
    let n = if args.get("limit").is_none() { 32 } else { args.frame("limit").unwrap_or(0) };
    if n == 0 || n > 64 { return Err("limit must be 1..64"); }
    if retired {
        let page=crate::archive::with_retired_catalog(root, |scope|
            list_page(scope,filter,&query,after,n,true,ticket))?;
        return Ok(page.unwrap_or_else(|| String::from("{\"items\":[],\"next_after\":null}")));
    }
    list_page(root,filter,&query,after,n,false,None)
}


fn list_page(root:&Path, filter:&str, query:&str, after:&str, n:usize, retired:bool, ticket:Option<&Ticket>) -> Check<String> {
    let mut page: Vec<String> = Vec::with_capacity(n+1);
    for (i, entry) in std::fs::read_dir(root).map_err(|_| "cannot list library")?.enumerate() {
        if !retired && i >= MAX_SCAN { return Err("library exceeds 16384 entries"); }
        if let Some(t) = ticket { t.check()?; }
        let entry = entry.map_err(|_| "cannot read library entry")?;
        let key = entry.file_name();
        let name = match key.to_str() { Some(s) if s > after => s, _ => continue };
        let tag = match kind(name) { Ok(t) if filter == "all" || t == filter => t, _ => continue };
        if retired && !matches!(tag,"pack"|"project") { continue; }
        if !query.is_empty() && !name.to_ascii_lowercase().contains(query) { continue; }
        let pos = page.partition_point(|k| k.as_str() < name);
        if pos > n { continue; }
        let meta = entry.metadata().map_err(|_| "resource changed during listing")?;
        // Archive discovery only uses directory metadata. Indexed bundles
        // may greatly exceed the original whole-buffer pack size.
        if !meta.file_type().is_file() || meta.nlink() != 1 || meta.len() == 0
            || (!matches!(tag,"pack"|"project") &&
                meta.len()>(if tag=="audio" { audio_cap(name) } else { limit(tag) }) as u64) { continue; }
        page.insert(pos, name.to_string());
        if page.len() > n+1 { let _ = page.pop(); }
    }
    let next = if page.len() > n { quoted(&page[n-1]) } else { "null".to_string() };
    let keys: Vec<String> = page.iter().take(n).map(|s| quoted(s)).collect();
    Ok(format!("{{\"items\":[{}],\"next_after\":{}}}", keys.join(","), next))
}

fn instrument_references(bank: &instrument::Instrument) -> Vec<String> {
    let refs:std::collections::BTreeSet<&str>=bank.sources().collect();
    refs.into_iter().map(str::to_string).collect()
}

// Collect the declared references, including instruments that happen not to
// be played. Repeated uses of one file are legal; duplicate pack rows aren't.
pub(crate) fn references(tag: &str, text: &str) -> Check<Vec<String>> {
    let mut refs = Vec::new();
    if tag == "instrument" {
        return Ok(instrument_references(&instrument::parse(text)?));
    } else if tag == "effect" {
        for path in preset::parse(text)?.sources() { refs.push(path.to_string()); }
    } else if tag == "pattern" {
        crate::pattern::parse(text)?;
    } else if tag == "recipe" {
        for row in text.lines() {
            let mut words: Vec<&str> = row.split_whitespace().take(4).collect();
            if words.first().copied()==Some("take") ||
                (words.first().copied()==Some("pattern") && words.get(2).map_or(false, |w| w.starts_with("take="))) {
                // Match the shared take grammar, including one overlong
                // token so invalid scopes cannot disguise a dependency.
                words.extend(row.split_whitespace().skip(4).take(3));
                if words.first().copied()==Some("take") {
                    refs.push(crate::recipe::take_reference(&words)?.to_string());
                    continue;
                }
                if crate::recipe::take_placement(&words)?.is_some() { continue; }
            }
            let name = match words.as_slice() {
                ["layer", path, ..] | ["instrument"|"pattern", _, path, ..]
                | ["effect", _, "preset" | "reverb", path] => *path,
                _ => continue,
            };
            let _ = kind(name)?;
            refs.push(name.to_string());
        }
    }
    refs.sort();
    refs.dedup();
    Ok(refs)
}

// The pack has no license fallback for audio: every sample carries its own
// license identifier and origin. Both are metadata, never instructions.

struct Manifest<'a> {
    name: &'a str,
    version: &'a str,
    numbers: [u32; 3],
    files: Vec<&'a str>,
}

fn manifest(text: &str) -> Check<Manifest<'_>> {
    if text.len() > TEXT { return Err("pack manifest exceeds 32768 bytes"); }
    let mut lines = text.lines();
    let head: Vec<&str> = lines.next().unwrap_or("").split_whitespace().collect();
    if head.len() != 4 || head[0] != "pack" || head[1] != "1" { return Err("expected pack 1 NAME MAJOR.MINOR.PATCH"); }
    let name = head[2];
    if name.len() > 48 || !name.as_bytes()[0].is_ascii_alphanumeric()
        || !name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_') {
        return Err("pack names use 1..48 alphanumeric, underscore or hyphen characters");
    }
    let version = head[3];
    let parts: Vec<&str> = version.split('.').collect();
    if parts.len() != 3 { return Err("expected MAJOR.MINOR.PATCH"); }
    let mut numbers = [0u32; 3];
    for (i, part) in parts.iter().enumerate() {
        numbers[i] = part.parse().map_err(|_| "expected unsigned version numbers")?;
        if numbers[i].to_string() != *part { return Err("noncanonical version number"); }
    }
    let mut files: Vec<&str> = Vec::new();
    for row in lines {
        let words: Vec<&str> = row.split_whitespace().collect();
        if words.is_empty() || words[0].starts_with('#') { continue; }
        if words.len() < 2 || files.len() >= MEMBERS { return Err("invalid row or over 128 pack resources"); }
        let file = words[1];
        match (words[0], kind(file)?) {
            ("sample"|"loop"|"stem"|"vocal"|"ir"|"oneshot", "audio") if words.len() >= 4 => {}
            ("instrument"|"preset", "instrument") | ("effect"|"rack"|"preset", "effect")
            | ("pattern"|"groove", "pattern") | ("template"|"song"|"clip", "recipe") if words.len() == 2 => {}
            _ => return Err("resource kind/extension mismatch or missing audio LICENSE ORIGIN"),
        }
        if files.iter().any(|n| n.eq_ignore_ascii_case(file)) { return Err("duplicate or case-colliding pack member"); }
        files.push(file);
    }
    if files.is_empty() { return Err("empty pack"); }
    Ok(Manifest { name, version, numbers, files })
}

// One content checksum covers all length prefixes, manifest and literal bytes.
// It is independent of installation directory, timestamps and file permissions.

fn bundle(root: &Path, text: &str) -> Check<Vec<u8>> {
    let spec = manifest(text)?;
    let mut out = HEADER.to_vec();
    out.extend_from_slice(&(text.len() as u32).to_le_bytes());
    out.extend_from_slice(text.as_bytes());
    for file in spec.files {
        let data = read(root, file, PACK.saturating_sub(out.len() + 12))?;
        out.extend_from_slice(&(data.len() as u32).to_le_bytes());
        out.extend_from_slice(&data);
    }
    let sum = digest(&out);
    out.extend_from_slice(&sum.to_le_bytes());
    Ok(out)
}

fn record<'a>(tail: &mut &'a [u8], cap: usize) -> Check<&'a [u8]> {
    if tail.len() < 4 { return Err("missing pack record length"); }
    let len = u32::from_le_bytes([tail[0], tail[1], tail[2], tail[3]]) as usize;
    if len == 0 || len > cap || len > tail.len()-4 { return Err("invalid pack record length"); }
    let item = &tail[4..4+len];
    *tail = &tail[4+len..];
    Ok(item)
}


struct Snapshot<'a> {
    text: &'a str,
    spec: Manifest<'a>,
    data: Vec<&'a [u8]>,
}

fn unpack(bytes: &[u8]) -> Check<Snapshot<'_>> {
    if bytes.len() < HEADER.len()+12 || bytes.len() > PACK || !bytes.starts_with(HEADER) { return Err("not a Nora pack"); }
    let (body, check) = bytes.split_at(bytes.len()-8);
    if digest(body).to_le_bytes() != check { return Err("pack checksum mismatch"); }
    let mut tail = &body[HEADER.len()..];
    let text = source(record(&mut tail, TEXT)?)?;
    let spec = manifest(text)?;
    let mut data = Vec::new();
    for file in &spec.files { data.push(record(&mut tail, limit(kind(file)?))?); }
    if !tail.is_empty() { return Err("extra pack data"); }
    Ok(Snapshot { text, spec, data })
}

fn audio(name: &str, data: &[u8]) -> Check<()> {
    if file_open::flac_name(name) { let _ = flac::decode(data, 48 * 1024 * 1024)?; }
    else { let _ = master::decode(data)?; }
    Ok(())
}

// All pack reads and recipe parses target one private, assembled directory.
// Neighboring files in the author's library cannot mask a missing dependency.

fn validate(root: &Path, name: &str, data: &[u8], members: Option<&[&str]>,
    diagnostic:Option<&mut Option<crate::recipe::Diagnostic>>) -> Check<()> {
    let tag = kind(name)?;
    if tag == "audio" { return audio(name, data); }
    let text = source(data)?;
    let deps = references(tag, text)?;
    let mut budget = PACK;
    let mut checked_takes=std::collections::BTreeSet::new();
    if tag=="recipe" {
        let mut takes=crate::recipe::TakeMetadata::new();
        let mut remaining=crate::stream::PLAN_METADATA_BYTES;
        for line in text.lines() { takes.observe(line,&mut remaining)?; }
        takes.finish(&mut remaining,|path,cap| {
            if members.map_or(false,|names|!names.contains(&path)) { return Err("undeclared pack dependency"); }
            let body=read(root,path,cap.min(budget))?;
            budget-=body.len();
            checked_takes.insert(path.to_string());
            Ok(body)
        })?;
    }
    validate_dependencies(root,deps,members,&checked_takes,budget,None,
        if tag=="recipe" { diagnostic } else { None })?;
    if tag == "recipe" { crate::mcp::validate_recipe(root, text)?; }
    Ok(())
}


fn validate_dependencies(root: &Path, deps:Vec<String>, members:Option<&[&str]>,
    checked_takes:&std::collections::BTreeSet<String>, mut budget:usize, ticket:Option<&Ticket>,
    mut diagnostic:Option<&mut Option<crate::recipe::Diagnostic>>) -> Check<()> {
    let mut audio_budget=crate::stream::READ_BYTES;
    for dep in deps {
        audio_check_ticket(ticket)?;
        if checked_takes.contains(&dep) { continue; }
        if let Some(names) = members {
            if !names.contains(&dep.as_str()) { return Err("undeclared pack dependency"); }
        } else if file_open::source_name(&dep) {
            let mut clip=open_audio(root,&dep,false).map_err(|reason| {
                if reason=="missing library resource" {
                    if let Some(out)=diagnostic.as_deref_mut() {
                        *out=Some(crate::recipe::Diagnostic::new(0,"asset",reason).with_scoped_audio(&dep));
                    }
                }
                reason
            })?;
            if clip.bytes>audio_budget { return Err("audio dependencies exceed stream read budget"); }
            audio_budget-=clip.bytes;
            validate_recording(&mut clip.file,&dep,clip.bytes,ticket)?;
            audio_unchanged(root,&dep,&clip)?;
        } else {
            let bytes = read(root, &dep, budget)?;
            budget -= bytes.len();
        }
    }
    audio_check_ticket(ticket)
}


fn stage(dir: &Path, pack: &Snapshot<'_>, installing: bool) -> Check<()> {
    std::fs::DirBuilder::new().mode(0o700).create(dir).map_err(|_| "cannot create staging directory")?;
    for (name, data) in pack.spec.files.iter().zip(pack.data.iter()) { write(dir, name, data, installing)?; }
    for (name, data) in pack.spec.files.iter().zip(pack.data.iter()) {
        validate(dir, name, data, Some(&pack.spec.files),None)?;
    }
    if installing { write(dir, "PACK.txt", pack.text.as_bytes(), true)?; }
    Ok(())
}


fn protect(root: &Path, target: &str) -> Check<()> {
    if kind(target)? == "pack" { return Ok(()); }
    let mut budget = 4 * 1024 * 1024;
    for (i, entry) in std::fs::read_dir(root).map_err(|_| "cannot inspect dependents")?.enumerate() {
        if i >= MAX_SCAN { return Err("library too large to check dependencies"); }
        let entry = entry.map_err(|_| "cannot read potential dependent")?;
        let key = entry.file_name();
        let name = match key.to_str() { Some(s) if s != target => s, _ => continue };
        let tag = match kind(name) { Ok(t @ ("instrument"|"effect"|"pattern"|"recipe")) => t, _ => continue };
        let data = read(root, name, budget)?;
        budget -= data.len();
        if references(tag, source(&data)?)?.iter().any(|r| r.eq_ignore_ascii_case(target)) {
            return Err("another resource uses this file; update that reference first");
        }
    }
    Ok(())
}

fn receipt_digest(name: &str, bytes: usize, hash: u64, extra: &str) -> Check<String> {
    Ok(format!("{{\"name\":{},\"kind\":{},\"bytes\":{},\"revision\":\"{:016x}\"{}}}",
        quoted(name), quoted(kind(name)?), bytes, hash, extra))
}
fn receipt(name: &str, bytes: &[u8], extra: &str) -> Check<String> {
    receipt_digest(name,bytes.len(),digest(bytes),extra)
}

fn describe(name: &str, bytes: &[u8], get: bool) -> Check<String> {
    let tag = kind(name)?;
    let mut info = String::new();
    if tag == "pack" {
        let pack = unpack(bytes)?;
        info = format!(",\"id\":{},\"version\":{},\"count\":{}",
            quoted(pack.spec.name), quoted(pack.spec.version), pack.spec.files.len());
        if get { info.push_str(&format!(",\"text\":{}", quoted(pack.text))); }
        else {
            let mut entries = Vec::new();
            for (file, data) in pack.spec.files.iter().zip(pack.data.iter()) {
                entries.push(receipt(file, data, "")?);
            }
            info.push_str(&format!(",\"members\":[{}]", entries.join(",")));
        }
    } else {
        let text = source(bytes)?;
        if get { info = format!(",\"text\":{}", quoted(text)); }
        else {
            let refs: Vec<String> = references(tag, text)?.iter().map(|s| quoted(s)).collect();
            info = format!(",\"references\":[{}]", refs.join(","));
        }
    }
    receipt(name, bytes, &info)
}

fn checked_revision(args: &Json, bytes: &[u8]) -> Check<()> {
    checked_digest(args,digest(bytes))
}
pub(crate) fn checked_digest(args: &Json, hash: u64) -> Check<()> {
    let revision = format!("{:016x}", hash);
    if args.field("revision") != Some(revision.as_str()) { return Err("missing or stale revision; read the resource again"); }
    Ok(())
}

fn bounded(args: &Json, key: &str, min: usize, max: usize) -> Check<usize> {
    args.frame(key).filter(|n| *n >= min && *n <= max).ok_or("event option is out of range")
}


fn read_events(root: &Path, name: &str, args: &Json) -> Check<String> {
    if !file_open::scoped_name(name, ".norn") || !args.only(&["action","name","revision","offset","limit","start_tick","end_tick"]) {
        return Err("read_events requires a .norn file and only event page options");
    }
    let data = read(root, name, TEXT)?;
    let offset = if args.get("offset").is_some() { bounded(args,"offset",0,512)? } else { 0 };
    // A cursor is an absolute note index in one revision, not a promise that
    // an edited resource kept its old page boundaries.
    if offset != 0 || args.get("revision").is_some() { checked_revision(args, &data)?; }
    let count = if args.get("limit").is_some() { bounded(args,"limit",1,64)? } else { 16 };
    let lo = if args.get("start_tick").is_some() { bounded(args,"start_tick",0,100_000_000)? } else { 0 };
    let hi = if args.get("end_tick").is_some() { bounded(args,"end_tick",1,100_000_001)? } else { 100_000_001 };
    if lo >= hi { return Err("expected start_tick before end_tick"); }
    let reader = crate::pattern::parse(source(&data)?)?;
    let mut next = "null".to_string();
    let mut page = Vec::new();
    let mut bends = Vec::new();
    let mut amps = Vec::new();
    for (index, (tick,key,velocity,duration)) in reader.notes.iter().enumerate().skip(offset) {
        if *tick >= hi as u64 { break; }
        if *tick < lo as u64 { continue; }
        if page.len() == count { next = index.to_string(); break; }
        page.push(format!("[{},{},{},{},{}]",index,tick,key,velocity,duration));
        if let Some(text) = reader.bends[index].as_ref().and_then(|s| s.strip_prefix("bend=")) {
            bends.push(format!("[{},{}]", index, quoted(text)));
        }
        if let Some(text) = reader.amps[index].as_ref().and_then(|s| s.strip_prefix("amp=")) {
            amps.push(format!("[{},{}]", index, quoted(text)));
        }
    }
    let bends = if bends.is_empty() { String::new() } else { format!(",\"bends\":[{}]",bends.join(",")) };
    let amps = if amps.is_empty() { String::new() } else { format!(",\"amps\":[{}]",amps.join(",")) };
    receipt(name, &data, &format!(",\"ppq\":{},\"event_count\":{},\"events\":[{}],\"next_offset\":{}{}{}",
        reader.ticks,reader.notes.len(),page.join(","),next,bends,amps))
}


struct Edit { index: usize, values: [Option<usize>; 4] }

fn edits(args: &Json, count: usize) -> Check<Vec<Edit>> {
    if args.get("edits").is_none() { return Ok(Vec::new()); }
    let rows = match args.get("edits") {
        Some(Json::Array(rows)) if !rows.is_empty() && rows.len() <= count => rows,
        _ => return Err("edits must address at least one and no more than the original event count"),
    };
    let mut seen = vec![false; count];
    let mut result: Vec<Edit> = Vec::with_capacity(rows.len());
    for row in rows {
        if !row.only(&["index","tick","key","velocity","duration"]) { return Err("unexpected event edit field"); }
        let index = bounded(row,"index",0,count - 1)?;
        if seen[index] { return Err("duplicate event edit index"); }
        seen[index] = true;
        let mut values = [None; 4];
        for (i,(field,lo,hi)) in [("tick",0,100_000_000),("key",0,127),("velocity",1,127),("duration",1,100_000_000)].iter().enumerate() {
            if row.get(field).is_some() { values[i] = Some(bounded(row,field,*lo,*hi)?); }
        }
        if values.iter().all(|v| v.is_none()) { return Err("event edit needs at least one changed field"); }
        result.push(Edit { index, values });
    }
    result.sort_by_key(|e|e.index);
    Ok(result)
}

// Rewrite only requested numeric tokens. Preserve comments, line endings,
// whitespace and unrelated spellings, including rows with equal tick times.
fn edit_text(text: &str, edits: &[Edit]) -> Check<String> {
    let mut out = String::with_capacity(text.len());
    let mut index = 0;
    let mut next = 0;
    for line in text.split_inclusive('\n') {
        let mut words = line.split_whitespace();
        if words.next() != Some("note") { out.push_str(line); continue; }
        if let Some(edit) = edits.get(next).filter(|e| e.index == index) {
            let mut cursor = line.find("note").ok_or("invalid note line")? + 4;
            out.push_str(&line[..cursor]);
            for value in &edit.values {
                let word = words.next().ok_or("missing note value")?;
                let at = cursor + line[cursor..].find(word).ok_or("missing note token")?;
                out.push_str(&line[cursor..at]);
                if let Some(v) = value { out.push_str(&v.to_string()); } else { out.push_str(word); }
                cursor = at + word.len();
            }
            out.push_str(&line[cursor..]);
            next += 1;
        } else {
            out.push_str(line);
        }
        index += 1;
    }
    if next != edits.len() { return Err("invalid event indexes"); }
    Ok(out)
}

fn patch_deletes(args: &Json, count: usize) -> Check<Vec<usize>> {
    let Some(value) = args.get("delete_indices") else { return Ok(Vec::new()); };
    let Json::Array(rows) = value else { return Err("delete_indices must contain original event indexes"); };
    if rows.is_empty() || rows.len() > count { return Err("delete index count exceeds original event count"); }
    let mut out = Vec::with_capacity(rows.len());
    for row in rows {
        let Json::Number(value) = row else { return Err("delete requires an original event index"); };
        out.push(value.parse::<usize>().ok().filter(|i| *i < count).ok_or("delete requires an original event index")?);
    }
    out.sort_unstable();
    if out.windows(2).any(|w| w[0] == w[1]) { return Err("duplicate delete index"); }
    Ok(out)
}


struct InsertNote { tick: usize, line: String }

fn patch_inserts(args: &Json) -> Check<Vec<InsertNote>> {
    let Some(value) = args.get("inserts") else { return Ok(Vec::new()); };
    let Json::Array(rows) = value else { return Err("inserts must contain note rows"); };
    if rows.is_empty() || rows.len() > crate::audio::MAX_EVENTS { return Err("inserts exceed the pattern event limit"); }
    let mut out = Vec::with_capacity(rows.len());
    for row in rows {
        if !row.only(&["tick","key","velocity","duration","bend","amp"]) { return Err("unexpected note insert field"); }
        let tick = bounded(row,"tick",0,100_000_000)?;
        let key = bounded(row,"key",0,127)?;
        let velocity = bounded(row,"velocity",1,127)?;
        let duration = bounded(row,"duration",1,100_000_000)?;
        let mut line = format!("note {} {} {} {}", tick,key,velocity,duration);
        if row.get("bend").is_some() {
            let curve = row.field("bend").ok_or("insert bend must be a contour string")?;
            let _ = crate::pitch::Curve::read(curve)?;
            line.push_str(" bend=");
            line.push_str(curve);
        }
        if row.get("amp").is_some() {
            let contour = row.field("amp").ok_or("insert amp must be a contour string")?;
            let _ = crate::note_amp::Authored::read(contour, crate::pitch::progress)?;
            line.push_str(" amp=");
            line.push_str(contour);
        }
        out.push(InsertNote {tick,line});
    }
    // Stable: equal-time inserted notes retain caller order.
    out.sort_by_key(|row| row.tick);
    Ok(out)
}

fn append_insert(out: &mut String, note: &InsertNote, eol: &str) {
    if !out.is_empty() && !out.ends_with('\n') { out.push_str(eol); }
    out.push_str(&note.line);
    out.push_str(eol);
}

fn patch_structure(text: &str, deleted: &[usize], inserted: &[InsertNote]) -> Check<String> {
    let mut out = String::with_capacity(text.len());
    let mut index = 0;
    let mut next = 0;
    let eol = if text.find('\n').map_or(false, |at| at > 0 && text.as_bytes()[at-1] == b'\r') {
        "\r\n"
    } else { "\n" };
    for line in text.split_inclusive('\n') {
        let mut words = line.split_whitespace();
        if words.next() == Some("note") {
            let was = index;
            index += 1;
            if deleted.binary_search(&was).is_ok() { continue; }
            let tick = words.next().and_then(|word| word.parse::<usize>().ok()).ok_or("invalid event tick")?;
            // Existing notes precede new ones at equal times. Surviving text,
            // expression fields and existing relative order stay untouched.
            while let Some(note) = inserted.get(next).filter(|row| row.tick < tick) {
                append_insert(&mut out,note,eol);
                next += 1;
            }
        }
        out.push_str(line);
    }
    for note in &inserted[next..] { append_insert(&mut out,note,eol); }
    Ok(out)
}


fn patch_events(root: &Path, scratch: &Path, name: &str, args: &Json) -> Check<String> {
    if !file_open::scoped_name(name, ".norn") ||
       !args.only(&["action","name","revision","edits","delete_indices","inserts"]) {
        return Err("patch_events requires a .norn file, revision and typed note operations");
    }
    let current = read(root,name,TEXT)?;
    checked_revision(args,&current)?;
    let text = source(&current)?;
    let original = crate::pattern::parse(text)?;
    let count = original.notes.len();
    let edits = edits(args,count)?;
    let deleted = patch_deletes(args,count)?;
    let inserted = patch_inserts(args)?;
    let total = edits.len() + deleted.len() + inserted.len();
    if total == 0 { return Err("patch_events requires at least one note operation"); }
    if edits.iter().any(|row| deleted.binary_search(&row.index).is_ok()) {
        return Err("cannot edit and delete the same original event");
    }
    let expected = count - deleted.len() + inserted.len();
    if expected == 0 || expected > crate::audio::MAX_EVENTS {
        return Err("patched pattern exceeds event budget or is empty");
    }
    let edited = if edits.is_empty() { String::new() } else { edit_text(text,&edits)? };
    let updated = if edits.is_empty() { text } else { &edited };
    let structural = !deleted.is_empty() || !inserted.is_empty();
    let staged = if structural { patch_structure(updated,&deleted,&inserted)? } else { String::new() };
    let next = if structural { &staged } else { updated };
    publish_pattern(root,scratch,name,&current,next)?;
    let extra = if structural {
        format!(",\"edited\":{},\"deleted\":{},\"inserted\":{}",edits.len(),deleted.len(),inserted.len())
    } else { format!(",\"edited\":{}",edits.len()) };
    receipt(name,next.as_bytes(),&extra)
}

// Both typed mutations publish through the same existing staged rename.
// Caller holds the scoped writer and checked the input revision under it.

fn publish_pattern(root: &Path, scratch: &Path, name: &str, prior: &[u8], next: &str) -> Check<()> {
    if next.len() > TEXT { return Err("patched pattern exceeds 32768 bytes"); }
    if next.as_bytes() == prior { return Ok(()); }
    crate::pattern::parse(next)?;
    write(scratch, "pending", next.as_bytes(), true)?;
    std::fs::rename(scratch.join("pending").as_path(), root.join(name).as_path()).map_err(|_| "cannot replace resource")?;
    Ok(())
}

fn optional_uint(args: &Json, name: &str, default: usize, lo: usize, hi: usize, why: &'static str) -> Check<usize> {
    if args.get(name).is_none() { return Ok(default); }
    args.frame(name).filter(|&n| n >= lo && n <= hi).ok_or(why)
}

fn signed(value: &Json, lo: i32, hi: i32, why: &'static str) -> Check<i32> {
    if let Json::Number(n) = value {
        return n.parse::<i32>().ok().filter(|&x| x >= lo && x <= hi).ok_or(why);
    }
    Err(why)
}

fn optional_int(args: &Json, name: &str, default: i32, lo: i32, hi: i32, why: &'static str) -> Check<i32> {
    match args.get(name) {
        Some(v) => signed(v, lo, hi, why),
        None => Ok(default),
    }
}

fn transform_selection(args: &Json) -> Check<Selection> {
    let max = pattern_transform::MAX_TICK as usize;
    let start = optional_uint(args,"start_tick",0,0,max,"start_tick out of range")? as u64;
    let end = optional_uint(args,"end_tick",max+1,1,max+1,"end_tick out of range")? as u64;
    let mut keys=[true;128];
    if let Some(value) = args.get("keys") {
        if let Json::Array(array) = value {
            if array.is_empty() || array.len() > keys.len() { return Err("keys must contain 1..128 distinct MIDI keys"); }
            keys = [false;128];
            for v in array {
                let key = signed(v,0,127,"keys must contain MIDI integers 0..127")? as usize;
                if keys[key] { return Err("duplicate selection key"); }
                keys[key] = true;
            }
        } else { return Err("keys must be an array"); }
    }
    Ok(Selection {start,end,keys})
}

fn transform_ops(args: &Json) -> Check<Vec<Op>> {
    let rows = match args.get("ops") {
        Some(Json::Array(rows)) if !rows.is_empty() && rows.len() <= pattern_transform::MAX_TRANSFORMS => rows,
        _ => return Err("ops must contain 1..8 transforms"),
    };
    let max = pattern_transform::MAX_TICK as usize;
    let mut ops = Vec::with_capacity(rows.len());
    for row in rows {
        let op = match row.field("op") {
            Some("quantize") => {
                if !row.only(&["op","grid_ticks","strength_milli","groove_ticks"]) { return Err("unexpected quantize field"); }
                let mut groove = Vec::new();
                if let Some(value) = row.get("groove_ticks") {
                    if let Json::Array(values) = value {
                        if values.len() > 32 { return Err("groove_ticks has at most 32 offsets"); }
                        groove = Vec::with_capacity(values.len());
                        for v in values { groove.push(signed(v,-50_000_000,50_000_000,"groove_ticks expects signed tick offsets")?); }
                    } else { return Err("groove_ticks must be an array"); }
                }
                let grid = row.frame("grid_ticks").filter(|v| *v > 0 && *v <= max).ok_or("quantize needs grid_ticks in range")? as u64;
                let strength = optional_uint(row,"strength_milli",1000,0,1000,"quantize strength_milli outside 0..1000")? as u32;
                Op::Quantize { grid, strength, groove }
            }
            Some("shape") => {
                if !row.only(&["op","semitones","velocity_milli","velocity_add"]) { return Err("unexpected shape field"); }
                let semitones = optional_int(row,"semitones",0,-127,127,"semitones outside MIDI range")?;
                let velocity_milli = optional_uint(row,"velocity_milli",1000,0,2000,"velocity_milli outside 0..2000")? as u32;
                let velocity_add = optional_int(row,"velocity_add",0,-126,126,"velocity_add outside -126..126")?;
                Op::Shape { semitones,velocity_milli,velocity_add }
            }
            Some("humanize") => {
                if !row.only(&["op","seed","timing_ticks","velocity"]) { return Err("unexpected humanize field"); }
                let seed = row.frame("seed").filter(|v| *v <= u32::MAX as usize).ok_or("humanize requires an integer seed 0..4294967295")? as u32;
                let timing = optional_uint(row,"timing_ticks",0,0,9600,"humanize timing_ticks outside range")? as u32;
                let velocity = optional_uint(row,"velocity",0,0,126,"humanize velocity outside 0..126")? as u32;
                Op::Humanize { seed,timing,velocity }
            }
            Some("arp") => {
                if !row.only(&["op","step_ticks","gate_milli","chord_window_ticks","direction"]) { return Err("unexpected arp field"); }
                let step = row.frame("step_ticks").filter(|v| *v > 0 && *v <= max).ok_or("arp needs step_ticks in range")? as u64;
                let gate = optional_uint(row,"gate_milli",1000,1,1000,"arp gate_milli outside 1..1000")? as u32;
                let window = optional_uint(row,"chord_window_ticks",0,0,max,"arp chord_window_ticks outside range")? as u64;
                let direction = if row.get("direction").is_none() { Direction::Up } else {
                    match row.field("direction") {
                        Some("up") => Direction::Up,
                        Some("down") => Direction::Down,
                        Some("up_down") => Direction::UpDown,
                        _ => return Err("arp direction must be up, down or up_down"),
                    }
                };
                Op::Arp { step,gate,window,direction }
            }
            _ => return Err("unknown transform op; expected quantize, shape, humanize or arp"),
        };
        ops.push(op);
    }
    Ok(ops)
}


fn transform_events(root: &Path, scratch: &Path, name: &str, args: &Json) -> Check<String> {
    if !file_open::scoped_name(name, ".norn") || !args.only(&["action","name","revision","ops","keys","start_tick","end_tick"]) {
        return Err("transform_events requires a .norn file, revision, ops and only event selection options");
    }
    let current = read(root, name, TEXT)?;
    checked_revision(args, &current)?;
    let text = source(&current)?;
    let original = crate::pattern::parse(text)?;
    let scope = transform_selection(args)?;
    let ops = transform_ops(args)?;
    let result = pattern_transform::transform(&original.notes, original.ticks, &scope, &ops)?;
    let fields = |changed: bool| format!(",\"selected\":{},\"event_count\":{},\"changed\":{}",
        result.selected,result.rows.len(),changed);
    if !result.changed { return receipt(name, &current, &fields(false)); }
    let next = pattern_transform::rewrite_source(text, &original.notes, &result, TEXT)?;
    let changed = next.as_bytes() != current.as_slice();
    publish_pattern(root, scratch, name, &current, &next)?;
    receipt(name, next.as_bytes(), &fields(changed))
}

// Loose recordings share codec admission with the reader. The full content
// digest stays compatible with old receipts, but no clip-sized allocation
// is needed for a revision, transfer, or validation.
type AudioStamp = [u64;8];

struct LooseAudio { file: std::fs::File, bytes: usize, version: AudioStamp, artifact: bool }


fn audio_stamp(meta: &std::fs::Metadata, artifact: bool) -> Check<AudioStamp> {
    // Nora may publish a named render alias linked to its opaque output.
    // Assets and all other library sources still require exactly one name.
    if !meta.file_type().is_file() || (meta.nlink()!=1 && !(artifact && meta.nlink()==2)) {
        return Err("expected a private regular file, not a link");
    }
    Ok([meta.dev(),meta.ino(),meta.len(),meta.mtime() as u64,meta.mtime_nsec() as u64,
        meta.ctime() as u64,meta.ctime_nsec() as u64,meta.nlink()])
}


fn open_audio(root: &Path, name: &str, artifact: bool) -> Check<LooseAudio> {
    if !file_open::source_name(name) { return Err("WAV or FLAC asset must be a portable basename"); }
    let (file,bytes)=open_resource(root,name,audio_cap(name),artifact)?;
    let version=audio_stamp(&file.metadata().map_err(|_|"cannot stat opened recording")?,artifact)?;
    if version[2]!=bytes { return Err("recording changed before processing"); }
    Ok(LooseAudio { file,bytes:bytes as usize,version,artifact })
}


fn audio_unchanged(root: &Path, name: &str, clip: &LooseAudio) -> Check<()> {
    let opened=clip.file.metadata().map_err(|_|"cannot recheck opened recording")?;
    let path=std::fs::symlink_metadata(root.join(name).as_path()).map_err(|_|"recording changed during processing")?;
    if audio_stamp(&opened,clip.artifact)?!=clip.version || audio_stamp(&path,clip.artifact)?!=clip.version {
        return Err("recording changed during processing");
    }
    Ok(())
}

fn audio_check_ticket(ticket: Option<&Ticket>) -> Check<()> {
    if let Some(t)=ticket { t.check()?; }
    Ok(())
}

fn audio_commit(ticket: Option<&Ticket>) -> Check<()> {
    if let Some(t)=ticket { t.commit()?; }
    Ok(())
}


enum RecordingLayout { Wave(crate::wave::Layout), Flac(flac::Layout) }


fn recording_layout(file: &mut std::fs::File, name: &str, bytes: usize, ticket: Option<&Ticket>) -> Check<RecordingLayout> {
    audio_check_ticket(ticket)?;
    if file_open::flac_name(name) {
        crate::mcp::read_flac_layout(file,bytes).map(RecordingLayout::Flac)
    } else {
        let mut budget=bytes;
        crate::mcp::read_layout(file,bytes,&mut budget).map(RecordingLayout::Wave)
    }
}


pub(crate) fn validate_recording(file: &mut std::fs::File, name: &str, bytes: usize, ticket: Option<&Ticket>) -> Check<()> {
    match recording_layout(file,name,bytes,ticket)? {
        RecordingLayout::Flac(layout) => {
            let mut work=flac::MAX_DECODE_WORK;
            // An empty requested PCM window still checks every FLAC frame CRC
            // and verifies the exact tail. Nothing proportional to duration survives.
            let _=flac::decode_source_window(bytes,&layout,0,0,&mut work,&||audio_check_ticket(ticket),
                |offset,buf|crate::mcp::read_flac_at(file,offset,buf))?;
        },
        RecordingLayout::Wave(layout) => {
            // PCM16/24 admit every bit pattern; floats need the existing
            // finite/headroom parser on each bounded frame-aligned window.
            if matches!(&layout.format,crate::wave::Format::Float32) {
                let mut start=0;
                let mut budget=layout.sample_bytes;
                let width=layout.frame_bytes();
                while start<layout.frames() {
                    audio_check_ticket(ticket)?;
                    let frames=(layout.frames()-start).min(flac::IO_BYTES/width);
                    let _=crate::mcp::read_clip(file,&layout,start,frames,&mut budget,crate::stream::WINDOW_BYTES,false)?;
                    start+=frames;
                }
            }
        },
    }
    audio_check_ticket(ticket)
}


fn scan_recording(clip: &mut LooseAudio, mut target: Option<&mut std::fs::File>, ticket: Option<&Ticket>) -> Check<u64> {
    audio_check_ticket(ticket)?;
    clip.file.seek(SeekFrom::Start(0)).map_err(|_|"cannot seek recording")?;
    let mut page=vec![0u8;flac::IO_BYTES.min(clip.bytes)];
    let mut remaining=clip.bytes;
    let mut hash=CONTENT_INIT;
    while remaining!=0 {
        audio_check_ticket(ticket)?;
        let n=remaining.min(page.len());
        let buffer=&mut page[..n];
        clip.file.read_exact(buffer).map_err(|_|"recording changed or was truncated")?;
        hash=digest_more(hash,buffer);
        if let Some(output)=target.as_mut() {
            output.write_all(buffer).map_err(|_|"cannot copy complete recording; check disk space")?;
        }
        remaining-=n;
    }
    audio_check_ticket(ticket)?;
    Ok(hash)
}

pub(crate) fn cancellable_audio(args: &Json) -> bool {
    matches!(args.field("action"),Some("get"|"inspect"|"create"|"replace"|"delete"|"export")) &&
        args.field("name").map_or(false,file_open::source_name)
}


fn loose_audio_read(root: &Path, name: &str, args: &Json, ticket: Option<&Ticket>) -> Check<String> {
    if !args.only(&["action","name"]) { return Err("unexpected read option"); }
    let mut clip=open_audio(root,name,false)?;
    validate_recording(&mut clip.file,name,clip.bytes,ticket)?;
    let hash=scan_recording(&mut clip,None,ticket)?;
    let rights=if args.field("action")==Some("inspect") {
        crate::archive::inspected_source_rights(root,name,clip.bytes as u64,hash)?
    } else { String::new() };
    audio_unchanged(root,name,&clip)?;
    receipt_digest(name,clip.bytes,hash,&rights)
}


fn loose_audio_copy(root: &Path, staging_root: &Path, temp: &str, name: &str,
    source_root: &Path, from: &str, artifact: bool, previous: Option<&LooseAudio>,
    action: &str, ticket: Option<&Ticket>) -> Check<String> {
    let mut input=open_audio(source_root,from,artifact)?;
    let dest=if action=="export" { staging_root.join(name) } else { root.join(name) };
    let exists=if action=="export" { "cannot export; output must not exist" } else { "cannot create; resource must not exist" };
    if action!="replace" {
        match std::fs::symlink_metadata(dest.as_path()) {
            Err(e) if e.kind()==std::io::ErrorKind::NotFound => {},
            _=>return Err(exists),
        }
    }
    let _=recording_layout(&mut input.file,from,input.bytes,ticket)?;
    let pending=staging_root.join(temp);
    audio_check_ticket(ticket)?;
    let mut stage=resource_file(staging_root,temp,true)?;
    let prepared=(|| -> Check<u64> {
        let hash=scan_recording(&mut input,Some(&mut stage),ticket)?;
        audio_unchanged(source_root,from,&input)?;
        // Decode only the frames needed to prove format integrity, from
        // the private recording that will actually be published.
        validate_recording(&mut stage,name,input.bytes,ticket)?;
        stage.sync_all().map_err(|_|"cannot sync recording file")?;
        audio_unchanged(source_root,from,&input)?;
        if let Some(p)=previous { audio_unchanged(root,name,p)?; }
        audio_commit(ticket)?;
        Ok(hash)
    })();
    drop(stage);
    let result=prepared.and_then(|hash| {
        if action=="replace" {
            std::fs::rename(pending.as_path(),dest.as_path()).map_err(|_|"cannot replace resource")?;
        } else {
            std::fs::hard_link(pending.as_path(),dest.as_path()).map_err(|_|exists)?;
        }
        receipt_digest(name,input.bytes,hash,if action=="export" { ",\"exported\":true" } else { "" })
    });
    let _=std::fs::remove_file(pending.as_path());
    result
}


fn change_audio(root: &Path, outputs: &Path, scratch: &Path, args: &Json,
    action: &str, name: &str, ticket: Option<&Ticket>) -> Check<String> {
    audio_check_ticket(ticket)?;
    if action=="export" {
        if !args.only(&["action","name"]) { return Err("unexpected transfer option"); }
        let temp=format!(".nora-{}.part",crate::mcp::job_id()?);
        return loose_audio_copy(root,outputs,&temp,name,root,name,false,None,action,ticket);
    }
    let prior=if action=="create" { None } else {
        let mut prior=open_audio(root,name,false)?;
        let hash=scan_recording(&mut prior,None,ticket)?;
        checked_digest(args,hash)?;
        audio_unchanged(root,name,&prior)?;
        Some(prior)
    };
    if action=="delete" {
        if !args.only(&["action","name","revision"]) { return Err("unexpected delete option"); }
        protect(root,name)?;
        audio_unchanged(root,name,prior.as_ref().ok_or("missing recording revision")?)?;
        audio_commit(ticket)?;
        std::fs::remove_file(root.join(name).as_path()).map_err(|_|"cannot delete resource")?;
        return Ok(format!("{{\"deleted\":{}}}",quoted(name)));
    }
    if action=="create" {
        if !args.only(&["action","name","text","from","artifact"]) { return Err("unexpected create option"); }
    } else if !args.only(&["action","name","text","from","artifact","revision"]) { return Err("unexpected replace option"); }
    if args.get("text").is_some() { return Err("audio requires from or artifact, not text"); }
    match (args.field("from"),args.field("artifact")) {
        (Some(from),None) => {
            if !file_open::source_name(from) || file_open::wav_name(from)!=file_open::wav_name(name) {
                return Err("use an existing recording with the same container");
            }
            loose_audio_copy(root,scratch,"pending",name,root,from,false,prior.as_ref(),action,ticket)
        },
        (None,Some(handle)) => {
            if !file_open::wav_name(name) { return Err("output artifact requires a WAV destination"); }
            let from=crate::mcp::artifact_name(handle)?;
            loose_audio_copy(root,scratch,"pending",name,outputs,&from,true,prior.as_ref(),action,ticket)
        },
        _ => Err("audio requires exactly one of from or artifact"),
    }
}

const GLOBAL_LOCK: &str = ".nora-library-lock";
const PATTERN_WRITERS: &str = ".nora-pattern-writers";

pub(crate) fn pattern_write(args: &Json) -> bool {
    matches!(args.field("action"), Some("create"|"replace"|"patch_events"|"transform_events")) &&
        args.field("name").map_or(false, |name| file_open::scoped_name(name, ".norn"))
}


fn global_available(root: &Path) -> Check<()> {
    match std::fs::symlink_metadata(root.join(GLOBAL_LOCK).as_path()) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        _ => Err("library transaction in progress; retry the edit"),
    }
}

// Private coordination state, not a resource catalog. Keep this directory
// between writes so admission never races the last pattern removing it.

fn pattern_directory(folder: &Path, create: bool) -> Check<bool> {
    if create {
        match std::fs::DirBuilder::new().mode(0o700).create(folder) {
            Ok(()) => {},
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {},
            Err(_) => return Err("cannot create pattern writer directory"),
        }
    }
    match std::fs::symlink_metadata(folder) {
        Ok(meta) if meta.file_type().is_dir() && (meta.mode() & 0o077) == 0 => Ok(true),
        Err(e) if !create && e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        _ => Err("pattern writer directory must be a private real directory"),
    }
}


fn no_pattern_writers(folder: &Path) -> Check<()> {
    if !pattern_directory(folder, false)? { return Ok(()); }
    let mut entries = std::fs::read_dir(folder).map_err(|_| "cannot check active pattern edits")?;
    match entries.next() {
        None => Ok(()),
        Some(Ok(_)) => Err("pattern edits in progress; retry the transaction"),
        Some(Err(_)) => Err("cannot check active pattern edits"),
    }
}

// Same staged name and atomic publication for inline and descriptor inputs.

fn publish_pending(root: &Path, scratch: &Path, name:&str, action:&str) -> Check<()> {
    let temp=scratch.join("pending");
    let dest=root.join(name);
    if action=="create" {
        std::fs::hard_link(temp.as_path(),dest.as_path()).map_err(|_|"cannot create; resource must not exist")?;
    } else {
        std::fs::rename(temp.as_path(),dest.as_path()).map_err(|_|"cannot replace resource")?;
    }
    Ok(())
}

// The worker does not commit this path at claim: copy/validation are
// cancellable up to the same no-replace link or guarded rename.
pub(crate) fn cancellable_instrument_file(args:&Json) -> bool {
    matches!(args.field("action"),Some("create"|"replace")) && args.get("from").is_some() &&
        args.field("name").map_or(false,file_open::instrument_name)
}


fn instrument_revision(input:&mut TextSnapshot,ticket:Option<&Ticket>) -> Check<u64> {
    let mut left=input.bytes;
    let mut hash=CONTENT_INIT;
    let mut buffer=vec![0u8;(left as usize).min(flac::IO_BYTES)];
    while left>0 {
        audio_check_ticket(ticket)?;
        let n=(left as usize).min(buffer.len());
        input.file.read_exact(&mut buffer[..n]).map_err(|_|"instrument revision changed or was truncated")?;
        hash=digest_more(hash,&buffer[..n]);
        left-=n as u64;
    }
    Ok(hash)
}


fn change_instrument_file(root:&Path, scratch:&Path, args:&Json,
    action:&str, name:&str, ticket:Option<&Ticket>) -> Check<String> {
    audio_check_ticket(ticket)?;
    let mut allowed=vec!["action","name","from","from_revision"];
    if action=="replace" { allowed.push("revision"); }
    if !args.only(&allowed) { return Err("instrument file import requires from alone; replace also needs its revision"); }
    let from=args.field("from").ok_or("expected a scoped instrument source basename")?;
    if !file_open::instrument_name(from) { return Err("from must be a scoped .nori basename"); }
    if from.eq_ignore_ascii_case(name) { return Err("instrument source and destination must be distinct basenames"); }
    let mut previous=if action=="replace" {
        let mut p=text_snapshot(root,name,instrument::MAX_BYTES)?;
        checked_digest(args,instrument_revision(&mut p,ticket)?)?;
        text_still_current(root,name,&mut p)?;
        Some(p)
    } else {
        match std::fs::symlink_metadata(root.join(name).as_path()) {
            Err(e) if e.kind()==std::io::ErrorKind::NotFound => {},
            _ => return Err("cannot create; resource must not exist"),
        }
        None
    };
    let mut input=text_snapshot(root,from,instrument::MAX_BYTES)?;
    let mut pending=std::io::BufWriter::new(resource_file(scratch,"pending",false)?);
    let mut revision=CONTENT_INIT;
    let bank=instrument::parse_stream(&mut input.file,instrument::MAX_BYTES,|row| {
        audio_check_ticket(ticket)?;
        pending.write_all(row).map_err(|_|"cannot stage complete instrument; check disk space")?;
        revision=digest_more(revision,row);
        Ok(())
    })?;
    text_still_current(root,from,&mut input)?;
    if let Some(rev)=args.field("from_revision") {
        if rev!=format!("{:016x}",revision).as_str() { return Err("stale instrument source revision; inspect the source again"); }
    }
    let deps=instrument_references(&bank);
    drop(bank);
    validate_dependencies(root,deps,None,&std::collections::BTreeSet::new(),PACK,ticket,None)?;
    pending.flush().map_err(|_|"cannot flush staged instrument; check disk space")?;
    pending.get_ref().sync_all().map_err(|_|"cannot sync staged instrument; check disk space")?;
    drop(pending);
    text_still_current(root,from,&mut input)?;
    if let Some(p)=previous.as_mut() { text_still_current(root,name,p)?; }
    audio_commit(ticket)?;
    publish_pending(root,scratch,name,action)?;
    receipt_digest(name,input.bytes as usize,revision,"")
}

// Cooperative exclusive writer. All checks, including the revision guard,
// run AFTER taking this lock. Staging never changes an existing live file.

fn change(root: &Path, outputs: &Path, scratch: &Path, args: &Json,
          action: &str, name: &str, diagnostic:Option<&mut Option<crate::recipe::Diagnostic>>) -> Check<String> {
    let tag = kind(name)?;
    let dest = root.join(name);
    let staging = scratch.join("install");
    let mut previous = None;
    if action == "create" {
        if !args.only(&["action", "name", "text", "from"]) { return Err("unexpected create option"); }
    } else {
        let current = if tag == "pack" { crate::archive::legacy_pack_bytes(root,name,PACK)? }
            else { read(root,name,PACK)? };
        if action == "replace" || action == "delete" {
            checked_revision(args, &current)?;
            if action == "delete" {
                if !args.only(&["action", "name", "revision"]) { return Err("unexpected delete option"); }
                protect(root, name)?;
                std::fs::remove_file(dest.as_path()).map_err(|_| "cannot delete resource")?;
                return Ok(format!("{{\"deleted\":{}}}", quoted(name)));
            }
            if !args.only(&["action", "name", "text", "from", "revision"]) { return Err("unexpected replace option"); }
            if tag == "pack" { previous = Some(unpack(&current)?.spec.numbers); }
        } else {
            if !args.only(&["action", "name"]) { return Err("unexpected transfer option"); }
            if tag == "pack" {
                let pack = unpack(&current)?;
                if name != format!("{}.norp", pack.spec.name) { return Err("pack filename must match pack name"); }
                stage(staging.as_path(), &pack, action == "import")?;
                if action == "import" {
                    let folder = format!("{}-{}", pack.spec.name, pack.spec.version);
                    let path = root.join(folder.as_str());
                    match std::fs::symlink_metadata(path.as_path()) {
                        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                        _ => return Err("pack installation already exists or inaccessible"),
                    }
                    std::fs::rename(staging.as_path(), path.as_path()).map_err(|_| "cannot install pack")?;
                    return receipt(name, &current, &format!(",\"directory\":{}", quoted(&folder)));
                }
            } else {
                if action == "import" { return Err("import requires a staged .norp pack"); }
                validate(root, name, &current, None,None)?;
            }
            // The output root may be on a different filesystem.
            let temp_name = format!(".nora-{}.part", crate::mcp::job_id()?);
            let path = outputs.join(temp_name.as_str());
            let result = write(outputs, &temp_name, &current, true).and_then(|_| {
                std::fs::hard_link(path.as_path(), outputs.join(name).as_path())
                    .map_err(|_| "cannot export; output must not exist")
            });
            let _ = std::fs::remove_file(path.as_path());
            result?;
            return receipt(name, &current, ",\"exported\":true");
        }
    }
    if args.get("from").is_some() { return Err("use text, not from"); }
    let text = args.field("text").ok_or("expected source text")?;
    if text.is_empty() || text.len() > limit(tag).min(2 * TEXT) { return Err("empty or oversized source"); }
    let bytes = if tag == "pack" {
        let bytes = bundle(root, text)?;
        let pack = unpack(&bytes)?;
        if name != format!("{}.norp", pack.spec.name) { return Err("pack filename must match pack name"); }
        if previous.map_or(false, |version| version >= pack.spec.numbers) { return Err("increase the pack version"); }
        stage(staging.as_path(), &pack, false)?;
        bytes
    } else { text.as_bytes().to_vec() };
    if tag != "pack" { validate(root, name, &bytes, None,diagnostic)?; }
    write(scratch, "pending", &bytes, true)?;
    publish_pending(root,scratch,name,action)?;
    receipt(name, &bytes, "")
}

// Shared lock / private staging for legacy resources, pattern edits and archives.

fn transaction(root: &Path, pattern: Option<&str>, apply: impl FnOnce(&Path) -> Check<String>) -> Check<String> {
    let local = pattern.is_some();
    if local { global_available(root)?; }
    let writers = root.join(PATTERN_WRITERS);
    let lock = if let Some(name) = pattern {
        pattern_directory(writers.as_path(), true)?;
        writers.join(name.to_ascii_lowercase())
    } else { root.join(GLOBAL_LOCK) };
    std::fs::DirBuilder::new().mode(0o700).create(lock.as_path()).map_err(|_| {
        if local { "pattern busy or not writable; retry the edit" } else { "library busy or not writable" }
    })?;
    // Both entrants register before checking the other's gate. Racing
    // entrants can both retry, but they must not both change resources.
    let result = (if local { global_available(root) } else { no_pattern_writers(writers.as_path()) })
        .and_then(|_| apply(lock.as_path()));
    let _ = std::fs::remove_dir_all(lock.as_path());
    result
}


pub(crate) fn run(root: &Path, outputs: &Path, writable: bool, args: &Json, ticket: Option<&Ticket>,
    diagnostic:Option<&mut Option<crate::recipe::Diagnostic>>) -> Check<String> {
    for key in ["name", "kind", "text", "revision", "from", "from_revision", "artifact", "after", "q"] {
        if args.get(key).is_some() && args.field(key).is_none() { return Err("expected string option"); }
    }
    let action = args.field("action").ok_or("expected library action")?;
    if action == "list" { return list(root, args, ticket); }
    let name = args.field("name").ok_or("expected library name")?;
    if crate::archive::action(action) {
        if crate::archive::read_only(action) {
            return crate::archive::run(root, outputs, None, args, action, name, ticket);
        }
        if !writable { return Err("read-only library; host must set --writable-assets to enable writes"); }
        // These read a stable immutable container and publish only under the
        // separate outputs root; disjoint exports need no asset writer lock.
        if matches!(action, "archive_extract" | "archive_export") {
            return crate::archive::run(root, outputs, None, args, action, name, ticket);
        }
        return transaction(root, None, |scratch| {
            crate::archive::run(root, outputs, Some(scratch), args, action, name, ticket)
        });
    }
    let tag = kind(name)?;
    // Both ordinary and streaming recording export write under outputs.
    if action == "export" && writable { file_open::check_non_mint_output(name)?; }
    if cancellable_instrument_file(args) {
        if !writable { return Err("read-only library; host must set --writable-assets to enable writes"); }
        audio_check_ticket(ticket)?;
        return transaction(root,None,|scratch|change_instrument_file(root,scratch,args,action,name,ticket));
    }
    if cancellable_audio(args) {
        if matches!(action,"get"|"inspect") { return loose_audio_read(root,name,args,ticket); }
        if !writable { return Err("read-only library; host must set --writable-assets to enable writes"); }
        audio_check_ticket(ticket)?;
        return transaction(root,None,|scratch|change_audio(root,outputs,scratch,args,action,name,ticket));
    }
    if tag=="audio" && action=="import" { return Err("import requires a staged .norp pack; use create with from or artifact for loose audio"); }
    if action == "get" || action == "inspect" {
        if !args.only(&["action", "name"]) { return Err("unexpected read option"); }
        if matches!(tag,"pack"|"project") { return crate::archive::inspect_bundle(root,name,action == "get"); }
        if tag=="instrument" {
            // File-backed instrument plans can exceed a whole-file JSON read.
            // Use the same bounded metadata pages for large authored banks.
            return describe(name,&read(root,name,TEXT).map_err(|reason| {
                if reason=="empty, linked or oversized library resource" {
                    "instrument text is empty, linked or too large; use nora_inspect zone pages for a large instrument"
                } else { reason }
            })?,action=="get");
        }
        return describe(name, &read(root, name, PACK)?, action == "get");
    }
    if tag == "project" { return Err("use indexed archive actions for .norie"); }
    if action == "read_events" { return read_events(root, name, args); }
    if !matches!(action, "create"|"replace"|"delete"|"import"|"export"|"patch_events"|"transform_events") { return Err("unknown library action"); }
    if !writable { return Err("read-only library; host must set --writable-assets to enable writes"); }
    if action == "patch_events" && !pattern_write(args) { return Err("patch_events requires a .norn pattern"); }
    if action == "transform_events" && !pattern_write(args) { return Err("transform_events requires a .norn pattern"); }
    transaction(root, pattern_write(args).then_some(name), |scratch| {
        if action == "patch_events" { patch_events(root, scratch, name, args) }
        else if action == "transform_events" { transform_events(root, scratch, name, args) }
        else { change(root, outputs, scratch, args, action, name, diagnostic) }
    })
}
