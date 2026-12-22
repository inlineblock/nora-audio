// Shared indexed streaming container for reusable packs and editable projects.
// No caller-supplied host paths, decompression, audio payloads in JSON, or mmap.
use crate::{file_open, library, mcp::{self, Json, quoted}};
use crate::mcp_queue::Ticket;
use std::fs::File;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::Path;

type Check<T> = Result<T, &'static str>;
const MAGIC: &[u8] = b"NORAIDX2";
const END: &[u8] = b"NORAEND2";
const RECORD: u64 = 128;
const FOOTER: u64 = 48;
const PACK: u64 = u64::MAX;
const STAGE: &str = "install";
const RETIRED: &str = ".nora-retired";
const TEXT_LINE: usize = 4096;
const RECIPE_LINE: usize = 64 * 1024;
const WIDTH: usize = 256 * 1024;
const FNV_INIT: u64 = 14695981039346656037;


struct Limits { bytes: u64, entries: u64, manifest: u64 }


fn configured(key: &str, default: u64) -> Check<u64> {
    match std::env::var(key) {
        Ok(value) => value.parse::<u64>().ok().filter(|v| *v != 0).ok_or("invalid archive host limit"),
        Err(std::env::VarError::NotPresent) => Ok(default),
        Err(_) => Err("invalid archive host setting"),
    }
}

fn limits() -> Check<Limits> {
    Ok(Limits {
        bytes: configured("NORA_ARCHIVE_MAX_BYTES", 64 * 1024 * 1024 * 1024)?,
        entries: configured("NORA_ARCHIVE_MAX_MEMBERS", 65536)?,
        manifest: configured("NORA_ARCHIVE_MAX_MANIFEST", 32 * 1024 * 1024)?,
    })
}

fn grow(old: u64, more: u64, cap: u64) -> Check<u64> {
    old.checked_add(more).filter(|v| *v <= cap).ok_or("archive exceeds host byte limit")
}
fn sum(mut hash: u64, bytes: &[u8]) -> u64 {
    for byte in bytes { hash = (hash ^ *byte as u64).wrapping_mul(1099511628211); }
    hash
}
fn number(b: &[u8], offset: usize) -> u64 {
    let mut out = [0u8; 8];
    out.copy_from_slice(&b[offset..offset + 8]);
    u64::from_le_bytes(out)
}
fn suffix(name: &str) -> Check<&'static str> {
    if file_open::scoped_name(name,".norp") { Ok(".norp") }
    else if file_open::scoped_name(name,".norie") { Ok(".norie") }
    else { Err("expected scoped .norp or .norie basename") }
}
pub(crate) fn action(action: &str) -> bool {
    matches!(action, "archive_create"|"archive_inspect"|"archive_members"|"archive_get_notes"|"archive_extract"|"archive_export"|"archive_import"|"archive_replace"|"archive_retire"|"archive_restore")
}
pub(crate) fn read_only(action: &str) -> bool {
    matches!(action, "archive_inspect"|"archive_members"|"archive_get_notes")
}


fn open_file(root: &Path, name: &str, max: u64) -> Check<(File, u64)> {
    let path = root.join(name);
    let meta = std::fs::symlink_metadata(path.as_path()).map_err(|_| "missing archive or member")?;
    if !meta.file_type().is_file() || meta.nlink() != 1 { return Err("archive inputs must be private regular files"); }
    let file = std::fs::OpenOptions::new().read(true).custom_flags(file_open::read_flags(false)?)
        .open(path.as_path()).map_err(|_| "cannot open archive input")?;
    let live = file.metadata().map_err(|_| "cannot stat opened archive input")?;
    if !live.file_type().is_file() || live.nlink() != 1 || live.ino() != meta.ino() || live.dev() != meta.dev()
        || live.len() == 0 || live.len() > max {
        return Err("archive input changed or exceeds configured bound");
    }
    Ok((file, live.len()))
}
// Keep one private descriptor across the format probe and metadata read.
// Only .norp has a legacy v1 representation.

pub(crate) fn inspect_bundle(root: &Path, name: &str, get: bool) -> Check<String> {
    let ext = suffix(name)?;
    let (mut file,size) = open_file(root,name,u64::MAX)?;
    let mut magic = [0u8; 8];
    read(&mut file,&mut magic)?;
    if &magic != MAGIC {
        if ext != ".norp" { return Err("not a Nora indexed v2 archive"); }
        seek(&mut file,0)?;
        return library::legacy_pack(name,file,size,get,&magic);
    }
    let index = read_index(&mut file,size,&limits()?)?;
    let (info,_) = header_info(&mut file,&index,name,&mut Vec::new())?;
    if get { return Err("indexed v2 archive: use archive_inspect or archive_members for metadata, archive_get_notes for Markdown, archive_extract for one file"); }
    Ok(format!("{{{},\"bytes\":{},\"revision\":{},\"format\":2,\"browse\":\"archive_members\"}}",
        info,size,quoted(&archive_revision(&file,name)?)))
}

// Guard the legacy whole-buffer writer and transfers. A v2 archive
// has its own explicit revision and lifecycle; never hash/read it as v1.

pub(crate) fn legacy_pack_bytes(root: &Path, name: &str, cap: usize) -> Check<Vec<u8>> {
    let (mut file,size) = open_file(root,name,u64::MAX)?;
    let mut magic = [0u8;8];
    read(&mut file,&mut magic)?;
    if &magic == MAGIC { return Err("indexed v2 archive: use archive_replace, archive_retire or archive_import/export"); }
    seek(&mut file,0)?;
    library::read_opened(file,size,cap)
}

// A local stale-write guard, not a content digest or authorization. O(1)
// opened-inode metadata; copying to another volume requires inspect again.

fn archive_revision(file: &File,name: &str) -> Check<String> {
    let m=file.metadata().map_err(|_| "cannot recheck archive revision")?;
    if !m.file_type().is_file() || m.nlink()!=1 { return Err("archive must be a private regular file"); }
    let mut hash=sum(FNV_INIT,name.as_bytes());
    for v in [m.dev(),m.ino(),m.len(),m.mtime() as u64,m.mtime_nsec() as u64,m.ctime() as u64,m.ctime_nsec() as u64] {
        hash=sum(hash,&v.to_le_bytes());
    }
    Ok(format!("{:016x}",hash))
}

fn guard_revision(file: &File,name: &str,args: &Json) -> Check<()> {
    if args.field("revision")!=Some(archive_revision(file,name)?.as_str()) {
        return Err("missing or stale archive revision; inspect this version again");
    }
    Ok(())
}


fn create_file(root: &Path, name: &str) -> Check<File> {
    std::fs::OpenOptions::new().read(true).write(true).create_new(true).mode(0o600)
        .open(root.join(name).as_path()).map_err(|_| "cannot create private archive staging file")
}

fn seek(file: &mut File, n:u64) -> Check<()> {
    file.seek(SeekFrom::Start(n)).map(|_| ()).map_err(|_| "cannot seek archive file")
}

fn write(file: &mut File, b: &[u8]) -> Check<()> {
    file.write_all(b).map_err(|_| "cannot write archive; check disk space")
}

fn read(file: &mut File, b: &mut [u8]) -> Check<()> {
    file.read_exact(b).map_err(|_| "archive or source was truncated")
}

fn transfer(input: &mut File, dst: &mut File, n: u64, buffer: &mut [u8], ticket: Option<&Ticket>) -> Check<u64> {
    let mut left = n;
    let mut hash = FNV_INIT;
    while left > 0 {
        archive_check(ticket)?;
        let size = left.min(buffer.len() as u64) as usize;
        let block = &mut buffer[..size];
        read(input, block)?;
        write(dst, block)?;
        hash = sum(hash, block);
        left -= size as u64;
    }
    Ok(hash)
}


struct Header<'a> { kind: &'a str, name: &'a str, version: &'a str, entry: Option<&'a str>, master: Option<&'a str>, notes: Option<&'a str> }

fn header(text: &str) -> Check<Header<'_>> {
    let mut words: Vec<&str> = text.split_whitespace().collect();
    // One optional final notes argument. Older packs are byte-for-byte
    // unchanged and never enter this branch.
    let notes = if let Some(n) = words.last().copied().and_then(|v|v.strip_prefix("notes=")) {
        if !file_open::scoped_name(n,".md") { return Err("invalid notes Markdown basename"); }
        let _ = words.pop();
        Some(n)
    } else { None };
    let (kind, name, version, entry, master) = match words.as_slice() {
        ["pack","2",name,version] => ("pack",*name,*version,None,None),
        ["project","2",name,version,entry] if file_open::scoped_name(entry, ".nora") =>
            ("project",*name,*version,Some(*entry),None),
        ["project","2",name,version,entry,master] if file_open::scoped_name(entry, ".nora") => {
            let m = master.strip_prefix("master=").filter(|n|file_open::source_name(n)).ok_or("invalid playback master basename")?;
            ("project",*name,*version,Some(*entry),Some(m))
        },
        _ => return Err("expected pack 2 NAME VERSION or project 2 NAME VERSION FILE.nora [master=FILE.wav], followed by optional notes=FILE.md"),
    };
    if name.is_empty() || name.len() > 48 || !name.as_bytes()[0].is_ascii_alphanumeric()
        || !name.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b,b'_'|b'-')) {
        return Err("invalid archive name");
    }
    let _ = version_numbers(version)?;
    Ok(Header { kind, name, version, entry, master, notes })
}

fn version_numbers(version:&str) -> Check<[u32;3]> {
    let mut num=[0;3];
    let mut parts=version.split('.');
    for v in num.iter_mut() {
        let raw=parts.next().ok_or("version must use canonical MAJOR.MINOR.PATCH")?;
        *v=raw.parse::<u32>().ok().filter(|n|n.to_string()==raw).ok_or("version must use canonical MAJOR.MINOR.PATCH")?;
    }
    if parts.next().is_some() { return Err("version must use canonical MAJOR.MINOR.PATCH"); }
    Ok(num)
}
fn versioned_name(title:&Header<'_>,ext:&str) -> String {
    format!("{}-{}{}",title.name,title.version,ext)
}
fn named_identity(title:&Header<'_>, name:&str, ext:&str) -> bool {
    name==format!("{}{}",title.name,ext) || name==versioned_name(title,ext)
}


struct Row<'a> { role: &'a str, name: &'a str, license: Option<&'a str>, origin: String }

fn canonical_header(title:&Header<'_>) -> String {
    let mut out = if let Some(entry) = title.entry {
        if let Some(master) = title.master { format!("project 2 {} {} {} master={}",title.name,title.version,entry,master) }
        else { format!("project 2 {} {} {}",title.name,title.version,entry) }
    } else { format!("pack 2 {} {}",title.name,title.version) };
    if let Some(notes) = title.notes { out.push_str(&format!(" notes={}",notes)); }
    out.push('\n');
    out
}

fn row(text: &str) -> Check<Row<'_>> {
    let words: Vec<&str> = text.split_whitespace().collect();
    if words.len() < 2 { return Err("expected archive member row"); }
    let role = words[0];
    let name = words[1];
    let kind = library::kind(name)?;
    let audio = matches!((role,kind),("sample"|"loop"|"stem"|"vocal"|"ir"|"oneshot"|"master","audio"));
    let declared = audio || matches!((role,kind),
        ("instrument"|"preset","instrument") | ("rack"|"effect"|"preset","effect") |
        ("pattern"|"groove","pattern") | ("recipe"|"template"|"song"|"clip","recipe") | ("notes","notes"));
    if !declared || (words.len() < 4 && (audio || words.len() != 2)) {
        return Err("archive role/extension mismatch or missing audio LICENSE ORIGIN");
    }
    Ok(Row { role, name, license: if words.len() >= 4 { Some(words[2]) } else { None },
        origin: if words.len() >= 4 { words[3..].join(" ") } else { String::new() } })
}
fn normalized(r: &Row<'_>) -> String {
    if let Some(license) = r.license { format!("{} {} {} {}\n",r.role,r.name,license,r.origin) }
    else { format!("{} {}\n",r.role,r.name) }
}


fn line(reader: &mut impl BufRead, buf: &mut Vec<u8>) -> Check<bool> {
    buf.clear();
    // Bound *each* read before accepting a newline. Ordinary read_line can
    // allocate the entire remainder of a malformed manifest.
    let n = (&mut *reader).take((TEXT_LINE + 1) as u64).read_until(b'\n',buf)
        .map_err(|_| "cannot read archive manifest")?;
    if n > TEXT_LINE { return Err("archive manifest line exceeds 4096 bytes"); }
    Ok(n != 0)
}


struct Entry { name: String, offset: u64, bytes: u64, hash: u64 }

fn wire(e: &Entry) -> [u8; 128] {
    let mut raw = [0u8; 128];
    raw[..e.name.len()].copy_from_slice(e.name.as_bytes());
    raw[96..104].copy_from_slice(&e.offset.to_le_bytes());
    raw[104..112].copy_from_slice(&e.bytes.to_le_bytes());
    raw[112..120].copy_from_slice(&e.hash.to_le_bytes());
    raw
}


struct Index { count: u64, start: u64, manifest: u64, manifest_bytes: u64, entry: u64 }


fn read_index(file: &mut File, size: u64, names: &Limits) -> Check<Index> {
    if size < 8 + FOOTER || size > names.bytes { return Err("empty or oversized archive"); }
    let mut magic = [0u8; 8];
    seek(file,0)?; read(file,&mut magic)?;
    if &magic != MAGIC { return Err("not a Nora indexed v2 archive"); }
    let mut end = [0u8; 48];
    seek(file,size - FOOTER)?; read(file,&mut end)?;
    if &end[..8] != END { return Err("missing archive footer"); }
    let start = number(&end,8); let count = number(&end,16);
    let manifest = number(&end,24); let manifest_bytes = number(&end,32); let entry = number(&end,40);
    if count == 0 || count > names.entries || manifest < 8 || manifest_bytes == 0 || manifest_bytes > names.manifest
        || manifest.checked_add(manifest_bytes) != Some(start)
        || count.checked_mul(RECORD).and_then(|n| start.checked_add(n)) != Some(size - FOOTER)
        || (entry != PACK && entry >= count) {
        return Err("invalid archive footer bounds");
    }
    Ok(Index { count,start,manifest,manifest_bytes,entry })
}


fn entry(file: &mut File, index: &Index, number_:u64) -> Check<Entry> {
    if number_ >= index.count { return Err("archive member index out of range"); }
    let mut data = [0u8;128];
    seek(file,index.start + number_ * RECORD)?; read(file,&mut data)?;
    let n = data[..96].iter().position(|x| *x == 0).unwrap_or(96);
    if data[n..96].iter().any(|b| *b != 0) || data[120..].iter().any(|b| *b != 0) {
        return Err("invalid archive index padding");
    }
    let name = core::str::from_utf8(&data[..n]).map_err(|_| "invalid archive member UTF-8")?;
    let kind = library::kind(name)?;
    if matches!(kind,"pack"|"project") { return Err("nested archives are not indexed member resources"); }
    let e = Entry { name:name.to_string(), offset:number(&data,96), bytes:number(&data,104), hash:number(&data,112) };
    if e.offset < 8 || e.bytes == 0 || e.offset.checked_add(e.bytes).map_or(true, |v| v > index.manifest) {
        return Err("archive member outside payload bounds");
    }
    Ok(e)
}


fn look(file: &mut File, index: &Index, name: &str) -> Check<Entry> {
    let _ = library::kind(name)?;
    let key = name.to_ascii_lowercase();
    let mut lo = 0; let mut hi = index.count;
    while lo < hi {
        let middle = lo + (hi - lo) / 2;
        let record = entry(file,index,middle)?;
        let lower = record.name.to_ascii_lowercase();
        if lower.as_str() < key.as_str() { lo = middle + 1; }
        else if lower.as_str() > key.as_str() { hi = middle; }
        else if record.name == name { return Ok(record); }
        else { return Err("archive names match exact case"); }
    }
    Err("missing archive member")
}


fn header_info(file: &mut File, index: &Index, name: &str, temp: &mut Vec<u8>) -> Check<(String,Option<Entry>)> {
    let suffix = suffix(name)?;
    seek(file,index.manifest)?;
    let mut reader = BufReader::new((&mut *file).take(index.manifest_bytes));
    if !line(&mut reader,temp)? { return Err("missing archive manifest header"); }
    let title = header(library::source(temp)?)?;
    let entry_name = title.entry.map(|n| n.to_string());
    let playback = title.master.map(|n|n.to_string());
    let identity = named_identity(&title,name,suffix);
    let mut result = format!("\"kind\":{},\"name\":{},\"version\":{},\"entry\":{},\"master\":{},\"members\":{}",
        quoted(title.kind),quoted(title.name),quoted(title.version),entry_name.as_ref().map_or("null".to_string(), |s|quoted(s)),
        playback.as_ref().map_or("null".to_string(), |s|quoted(s)),index.count);
    if !identity || (suffix == ".norie") != entry_name.is_some() || (index.entry != PACK) != entry_name.is_some() {
        return Err("archive name, kind or entry does not match index");
    }
    drop(reader);
    if let Some(entry_name) = entry_name {
        if entry(file,index,index.entry)?.name != entry_name { return Err("invalid project entry record"); }
    }
    if let Some(playback) = playback { let _ = look(file,index,&playback)?; }
    let note = if let Some(key) = title.notes {
        let e = look(file,index,key)?;
        if e.bytes > library::limit("notes") as u64 { return Err("archive notes exceed Nora text parser limit"); }
        let mut rows = manifest_rows(file,index,temp,key)?;
        let mut buf = Vec::new();
        if !rows.next(file,&mut buf,TEXT_LINE)? { return Err("missing archive notes row"); }
        let found = row(library::source(&buf)?)?;
        if found.name != key || found.role != "notes" || normalized(&found).as_bytes()!=buf.as_slice() {
            return Err("archive notes must match the single declared notes row");
        }
        result.push_str(&format!(",\"notes\":{}",quoted(key)));
        Some(e)
    } else { None };
    Ok((result,note))
}

// The existing v2 index has no manifest pointers. Seek by the same
// case-folded key in its sorted text, not by reading the preceding rows.
// A probe spans at most one line each side of the midpoint. After the first
// match, a page reads consecutive rows on the already-open descriptor.

fn manifest_rows(file: &mut File, index: &Index, head: &[u8], name: &str) -> Check<Cursor> {
    let key = name.to_ascii_lowercase();
    let mut lo = index.manifest + head.len() as u64;
    let mut hi = index.start;
    let mut buf = [0u8; TEXT_LINE * 2];
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        let first = lo.max(mid.saturating_sub(TEXT_LINE as u64));
        let pivot = (mid - first) as usize;
        let end = pivot + (hi - mid).min(TEXT_LINE as u64) as usize;
        seek(file,first)?;
        read(file,&mut buf[..end])?;
        let a = match buf[..pivot].iter().rposition(|b| *b == b'\n') {
            Some(i) => i + 1,
            None if first == lo => 0,
            None => return Err("invalid archive manifest line"),
        };
        let b = pivot + buf[pivot..end].iter().position(|c| *c == b'\n')
            .ok_or("missing archive manifest newline")? + 1;
        if b - a > TEXT_LINE { return Err("invalid archive manifest line"); }
        let found = row(library::source(&buf[a..b])?)?.name.to_ascii_lowercase();
        if found < key { lo = first + b as u64; }
        else if found > key { hi = first + a as u64; }
        else {
            let start = first + a as u64;
            return Ok(Cursor::new(start,index.start-start));
        }
    }
    Err("archive manifest/index mismatch")
}

// Expose only declared credits, never neighboring paths or file contents.
// Withhold common local references, private links and contact details;
// a preview is not a sanitizer for the original, unchanged manifest.
fn private_credit(value: &str) -> bool {
    value.split_whitespace().any(|token| {
        let lower = token.to_ascii_lowercase();
        let t = lower.trim_start_matches(|c| matches!(c, '"' | '\'' | '(' | '[' | '<'));
        let pinned = t.split_once('@').map_or(false, |(repo,rev)| {
            let hash = rev.split('/').next().unwrap_or("");
            repo.contains('/') && !repo.contains(':') && hash.len() == 40 && hash.bytes().all(|b| b.is_ascii_hexdigit())
        });
        t.starts_with('/') || t.starts_with('~') || t.starts_with("./") || t.starts_with("../")
            || t.contains('\\') || t.contains("file:") || t.contains(":/users/") || t.contains(":/home/") || t.contains('=') || t.contains('?')
            || t.contains('#') || (t.contains('@') && !pinned) || t == "bearer"
            || t.contains(":/") && !t.starts_with("https://") && !t.starts_with("http://")
    })
}

fn rights(r: &Row<'_>) -> String {
    let Some(license) = r.license else { return "null".to_string(); };
    // ORIGIN was free text. Never infer a creator from a URL or prose.
    let (origin,creator) = match r.origin.rsplit_once(" | creator=") {
        Some((source,credit)) if !source.is_empty() && !credit.is_empty() => (source,Some(credit)),
        _ => (r.origin.as_str(),None),
    };
    if private_credit(license) { return "{\"redacted\":true}".to_string(); }
    if private_credit(origin) || creator.map_or(false,private_credit) {
        return format!("{{\"license\":{},\"redacted\":true}}",quoted(license));
    }
    let extra = creator.map_or(String::new(), |c|format!(",\"creator\":{}",quoted(c)));
    format!("{{\"license\":{},\"origin\":{}{}}}",quoted(license),quoted(origin),extra)
}


fn item(file: &mut File, rows: &mut Cursor, head: &[u8], e: &Entry, buf: &mut Vec<u8>) -> Check<String> {
    if !rows.next(file,buf,TEXT_LINE)? { return Err("missing archive manifest row"); }
    let r = row(library::source(buf)?)?;
    let title = header(library::source(head)?)?;
    if r.name != e.name || normalized(&r).as_bytes() != buf.as_slice()
        || (r.role == "master") != (title.master == Some(r.name))
        || (r.role == "notes") != (title.notes == Some(r.name)) {
        return Err("archive manifest/index mismatch");
    }
    Ok(format!("{{\"name\":{},\"offset\":{},\"bytes\":{},\"checksum\":\"{:016x}\",\"role\":{},\"rights\":{}}}",
        quoted(&e.name),e.offset,e.bytes,e.hash,quoted(r.role),rights(&r)))
}


fn signature(file: &mut File, e:&Entry) -> Check<()> {
    if file_open::wav_name(&e.name) {
        if e.bytes < 12 { return Err("truncated WAV member"); }
        seek(file,e.offset)?;
        let mut prefix = [0u8;12]; read(file,&mut prefix)?;
        if &prefix[..4] != b"RIFF" || &prefix[8..] != b"WAVE" { return Err("invalid WAV member signature"); }
    } else if file_open::flac_name(&e.name) {
        if e.bytes < 4 { return Err("truncated FLAC member"); }
        seek(file,e.offset)?;
        let mut prefix = [0u8;4]; read(file,&mut prefix)?;
        if &prefix != b"fLaC" { return Err("invalid FLAC member signature"); }
    }
    Ok(())
}

// Bounded manifest view on the stable archive descriptor. The index and
// dependency checks may reposition the file between manifest rows.

struct Cursor {
    pos: u64,
    end: u64,
    loaded: [u8;8192],
    at: usize,
    size: usize,
}
impl Cursor {
    fn new(start: u64, len: u64) -> Self {
        Self { pos:start,end:start+len,loaded:[0;8192],at:0,size:0 }
    }
    
    fn next(&mut self,file: &mut File,buf: &mut Vec<u8>,max:usize) -> Check<bool> {
        buf.clear();
        loop {
            if self.at == self.size {
                if self.pos == self.end { return Ok(!buf.is_empty()); }
                self.at = 0;
                self.size = (self.end-self.pos).min(self.loaded.len() as u64) as usize;
                seek(file,self.pos)?;
                read(file,&mut self.loaded[..self.size])?;
                self.pos += self.size as u64;
            }
            let byte = self.loaded[self.at]; self.at += 1;
            if buf.len() == max { return Err("archive text line exceeds its supported bound"); }
            buf.push(byte);
            if byte == b'\n' { return Ok(true); }
        }
    }
}

// Both full and selected import stream the same scoped instrument parser.

fn read_instrument_member(file: &mut File,e: &Entry,ticket: Option<&Ticket>) -> Check<crate::instrument::Instrument> {
    if e.bytes>crate::instrument::MAX_BYTES as u64 { return Err("archive instrument exceeds planning metadata budget"); }
    let mut parser=crate::instrument::Parser::new(crate::instrument::MAX_BYTES)?;
    let mut code=Cursor::new(e.offset,e.bytes);
    let mut buf=Vec::new();
    let mut checksum=FNV_INIT;
    while code.next(file,&mut buf,crate::instrument::LINE_BYTES)? {
        archive_check(ticket)?;
        checksum=sum(checksum,&buf);
        parser.line(&buf)?;
    }
    if checksum!=e.hash { return Err("archive instrument checksum mismatch"); }
    parser.finish()
}

// An inactive take is bounded pattern text, never a recording to decode.
// Use the exact indexed basename and verify the already staged body bytes.

fn take_pattern_body(file:&mut File,index:&Index,name:&str,cap:usize) -> Check<Vec<u8>> {
    if !file_open::scoped_name(name,".norn") { return Err("take requires a scoped pattern member"); }
    let e=look(file,index,name)?;
    if e.bytes>cap as u64 { return Err("take pattern exceeds archive metadata byte budget"); }
    let mut body=vec![0u8;e.bytes as usize];
    seek(file,e.offset)?;
    read(file,&mut body)?;
    if sum(FNV_INIT,&body)!=e.hash { return Err("archive take pattern checksum mismatch"); }
    Ok(body)
}

// Validate deterministic manifest/index binding and the dependency graph.
// Text sizes follow the existing *resource parser* budgets; binary member
// sizes follow only the archive's configured total bytes. No audio decode.

fn check_metadata(file: &mut File, index: &Index, name: &str, ticket: Option<&Ticket>) -> Check<String> {
    let mut text = Vec::new();
    let (info,notes) = header_info(file,index,name,&mut text)?;
    let mut cursor = Cursor::new(index.manifest,index.manifest_bytes);
    let mut expected_offset = 8;
    let mut previous = String::new();
    let mut take_remaining=crate::stream::PLAN_METADATA_BYTES;
    cursor.next(file,&mut text,TEXT_LINE)?;
    let title = header(library::source(&text)?)?;
    let expected_header = canonical_header(&title);
    let playback = title.master.map(|m|m.to_string());
    if expected_header.as_bytes() != text.as_slice() { return Err("archive manifest is not canonical"); }
    for i in 0..index.count {
        archive_check(ticket)?;
        if !cursor.next(file,&mut text,TEXT_LINE)? { return Err("archive manifest is missing rows"); }
        let r = row(library::source(&text)?)?;
        let e = entry(file,index,i)?;
        if (r.role == "master") != playback.as_ref().map_or(false, |m| m.as_str() == r.name) {
            return Err("playback master must match the single declared master row");
        }
        if (r.role == "notes") != notes.as_ref().map_or(false, |n| n.name == r.name) {
            return Err("archive notes must match the single declared notes row");
        }
        let lower = e.name.to_ascii_lowercase();
        if e.offset != expected_offset || lower <= previous || e.name != r.name || normalized(&r).as_bytes() != text.as_slice() {
            return Err("archive manifest/index mismatch, duplicate or noncontiguous member");
        }
        expected_offset += e.bytes;
        previous = lower;
        let tag = library::kind(&e.name)?;
        if tag == "audio" { signature(file,&e)?; }
        else if tag == "recipe" {
            // A project may preserve scores larger than the current runtime
            // request/parser limit. Check scoped references line by line and
            // hash the complete authored text without embedding or buffering
            // the recipe. Render admission is a separate operation.
            let mut code = Cursor::new(e.offset,e.bytes);
            let mut row = Vec::new();
            let mut hash = FNV_INIT;
            let mut takes=crate::recipe::TakeMetadata::new();
            while code.next(file,&mut row,RECIPE_LINE)? {
                archive_check(ticket)?;
                hash = sum(hash,&row);
                let authored=library::source(&row)?;
                let line=authored.strip_suffix('\n').unwrap_or(authored);
                let line=line.strip_suffix('\r').unwrap_or(line);
                takes.observe(line,&mut take_remaining)?;
                for dep in library::references(tag,line)? {
                    let _ = look(file,index,&dep)?;
                }
            }
            if hash != e.hash { return Err("archive recipe checksum mismatch"); }
            takes.finish(&mut take_remaining,|path,cap|take_pattern_body(file,index,path,cap))?;
        }
        else if tag == "instrument" {
            let bank=read_instrument_member(file,&e,ticket)?;
            for source in bank.sources() { let _=look(file,index,source)?; }
        }
        else {
            if e.bytes > library::limit(tag) as u64 { return Err("archive text member exceeds Nora text parser limit"); }
            seek(file,e.offset)?;
            let mut body = vec![0u8;e.bytes as usize];
            read(file,&mut body)?;
            if sum(FNV_INIT,&body) != e.hash { return Err("archive text member checksum mismatch"); }
            for dep in library::references(tag,library::source(&body)?)? {
                let _ = look(file,index,&dep)?;
            }
        }
    }
    if expected_offset != index.manifest || cursor.next(file,&mut text,TEXT_LINE)? {
        return Err("archive payload gap or undeclared manifest rows");
    }
    Ok(info)
}


fn occupied(path: &Path) -> Check<bool> {
    match std::fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(e) if e.kind()==std::io::ErrorKind::NotFound=>Ok(false),
        Err(_)=>Err("cannot check archive edition reservation"),
    }
}

// There are at most two spellings per indexed edition: the explicitly
// versioned basename and the original unversioned base. The base may
// represent a different edition, so read only its bounded header if present.

fn reserve_edition(root: &Path, target: &str, title: &Header<'_>, lim: &Limits,
    exact_collision: &'static str) -> Check<()> {
    if occupied(root.join(target).as_path())? { return Err(exact_collision); }
    let ext=suffix(target)?;
    let basename=format!("{}{}",title.name,ext);
    if target==basename {
        if occupied(root.join(versioned_name(title,ext).as_str()).as_path())? {
            return Err("archive edition already exists or is retired");
        }
    } else if occupied(root.join(basename.as_str()).as_path())? {
        let (mut file,size)=open_file(root,&basename,lim.bytes)?;
        let mut magic=[0u8;8];
        read(&mut file,&mut magic)?;
        if &magic!=MAGIC {
            // An existing v1 pack remains a separate legacy resource.
            if ext==".norp" && library::legacy_magic(&magic) { return Ok(()); }
            return Err("archive edition base is not a Nora archive");
        }
        let index=read_index(&mut file,size,lim)?;
        let mut info=Vec::new();
        let _=header_info(&mut file,&index,&basename,&mut info)?;
        let other=header(library::source(&info)?)?;
        if other.version==title.version { return Err("archive edition already exists or is retired"); }
    }
    Ok(())
}

enum Edition<'a> {
    Declared,
    Replace(&'a str,[u32;3]),
    Promote(&'a str),
}


fn stage_bundle(root: &Path, scratch: &Path, name: &str, raw: &mut impl BufRead, lim: &Limits,
    edition: Edition<'_>, ticket: Option<&Ticket>) -> Check<(File, u64, String)> {
    let mut text = Vec::new();
    if !line(raw,&mut text)? { return Err("empty archive manifest"); }
    let mut title = header(library::source(&text)?)?;
    let extension = suffix(name)?;
    if (extension == ".norie") != title.entry.is_some() { return Err("archive filename does not match manifest"); }
    let target=match edition {
        Edition::Replace(id,old) => {
            if title.name != id { return Err("replacement must keep the same archive identity"); }
            if version_numbers(title.version)?<=old { return Err("replacement must increase the archive version"); }
            versioned_name(&title,extension)
        },
        Edition::Promote(next) => {
            if version_numbers(next)?<=version_numbers(title.version)? {
                return Err("new edition must increase the manifest archive version");
            }
            title.version=next;
            let target=versioned_name(&title,extension);
            if name!=target { return Err("new edition requires its exact versioned archive filename"); }
            target
        },
        Edition::Declared => {
            if !named_identity(&title,name,extension) { return Err("archive filename does not match manifest"); }
            name.to_string()
        },
    };
    reserve_edition(root,&target,&title,lim,"cannot create archive; resource must not exist")?;
    let retired=root.join(RETIRED);
    if occupied(retired.as_path())? {
        retired_directory(retired.as_path(),false)?;
        reserve_edition(retired.as_path(),&target,&title,lim,"archive edition already exists or is retired")?;
    }
    let mut archive = create_file(scratch,"archive")?;
    let mut manifest_file = create_file(scratch,"manifest")?;
    let mut index_file = create_file(scratch,"index")?;
    let entry_name = title.entry.map(|n| n.to_string());
    let canonical = canonical_header(&title);
    let mut manifest_bytes = grow(0,canonical.len() as u64,lim.manifest)?;
    write(&mut manifest_file,canonical.as_bytes())?;
    write(&mut archive,MAGIC)?;
    let mut offset = MAGIC.len() as u64;
    let mut count = 0u64;
    let mut selected = PACK;
    let mut previous = String::new();
    let mut buf = vec![0u8;WIDTH];
    while line(raw,&mut text)? {
        archive_check(ticket)?;
        let t = library::source(&text)?.trim();
        if t.is_empty() || t.starts_with("#") { continue; }
        let mut fields=t.split_whitespace();
        let claimed=match (fields.next(),fields.next(),fields.next(),fields.next()) {
            (Some(role),Some(name),Some("attached-rights"),None) => {
                let capture=read_source_claim(root,name)?.ok_or("no retained rights for this member")?;
                if row(&capture.canonical)?.role!=role { return Err("retained rights do not match the declared member role"); }
                Some(capture)
            },
            _ => None,
        };
        let r=match &claimed { Some(c)=>row(&c.canonical)?,None=>row(t)? };
        let lower = r.name.to_ascii_lowercase();
        if lower <= previous { return Err("archive manifest names must be ordered by ASCII-folded basename and unique"); }
        previous = lower;
        if count == lim.entries { return Err("archive exceeds configured member count"); }
        let tag = library::kind(r.name)?;
        let cap = if matches!(tag,"audio"|"recipe") { lim.bytes } else { library::limit(tag) as u64 };
        let (mut member,bytes) = open_file(root,r.name,cap)?;
        let end = grow(offset,bytes,lim.bytes)?;
        let canonical = normalized(&r);
        manifest_bytes = grow(manifest_bytes,canonical.len() as u64,lim.manifest)?;
        // Check aggregate payload + metadata against the host cap *before*
        // another large member is copied. Actual writes can still hit ENOSPC.
        let record_bytes = (count+1).checked_mul(RECORD).ok_or("archive index exceeds configured bound")?;
        grow(grow(end,manifest_bytes,lim.bytes)?,grow(record_bytes,FOOTER,lim.bytes)?,lim.bytes)?;
        let mut e = Entry { name:r.name.to_string(),offset,bytes,hash:0 };
        e.hash = transfer(&mut member,&mut archive,bytes,&mut buf,ticket)?;
        if claimed.as_ref().map_or(false,|c|c.bytes!=bytes || c.checksum!=e.hash) {
            return Err("retained rights are stale for the current resource bytes");
        }
        let after = member.metadata().map_err(|_| "cannot recheck source after copying")?;
        if after.len() != bytes { return Err("member changed size during build"); }
        write(&mut index_file,&wire(&e))?;
        write(&mut manifest_file,canonical.as_bytes())?;
        if entry_name.as_ref().map_or(false, |n| n.as_str() == r.name) { selected = count; }
        count += 1; offset=end;
    }
    if count == 0 || (selected != PACK) != entry_name.is_some() { return Err("empty archive or missing project entry"); }
    let index_offset = offset + manifest_bytes;
    seek(&mut manifest_file,0)?;
    transfer(&mut manifest_file,&mut archive,manifest_bytes,&mut buf,ticket)?;
    seek(&mut index_file,0)?;
    transfer(&mut index_file,&mut archive,count*RECORD,&mut buf,ticket)?;
    let mut footer = [0u8;48];
    footer[..8].copy_from_slice(END);
    for (i,value) in [index_offset,count,offset,manifest_bytes,selected].iter().enumerate() {
        footer[8*(i+1)..8*(i+2)].copy_from_slice(&value.to_le_bytes());
    }
    write(&mut archive,&footer)?;
    let size = index_offset+count*RECORD+FOOTER;
    Ok((archive,size,target))
}


fn archive_create(root: &Path, scratch: &Path, name: &str, args: &Json, lim: &Limits,
    edition: Edition<'_>, ticket: Option<&Ticket>) -> Check<String> {
    let (mut staged,size,target) = match (args.get("manifest"),args.get("text")) {
        (Some(_),None) => {
            let manifest = args.field("manifest").ok_or("expected manifest basename")?;
            if !file_open::scoped_name(manifest,".txt") { return Err("archive manifest must be a scoped .txt resource"); }
            let (source,n) = open_file(root,manifest,lim.manifest)?;
            stage_bundle(root,scratch,name,&mut BufReader::new(source.take(n)),lim,edition,ticket)?
        },
        (None,Some(_)) => {
            let src = args.field("text").ok_or("expected inline archive manifest text")?;
            if src.is_empty() { return Err("empty archive manifest"); }
            if src.len() as u64 > lim.manifest { return Err("archive manifest exceeds configured byte limit"); }
            stage_bundle(root,scratch,name,&mut src.as_bytes(),lim,edition,ticket)?
        },
        _ => return Err("supply exactly one of manifest (.txt basename) or text (inline manifest)"),
    };
    let index = read_index(&mut staged,size,lim)?;
    let info = check_metadata(&mut staged,&index,&target,ticket)?;
    staged.sync_all().map_err(|_| "cannot sync archive file")?;
    drop(staged);
    archive_commit(ticket)?;
    std::fs::hard_link(scratch.join("archive").as_path(),root.join(target.as_str()).as_path())
        .map_err(|_| "cannot create archive; resource must not exist")?;
    Ok(format!("{{{},\"bytes\":{},\"archive\":{}}}",info,size,quoted(&target)))
}


fn publish_file(outputs: &Path, name: &str, ticket: Option<&Ticket>, build: impl FnOnce(&mut File) -> Check<()>) -> Check<()> {
    file_open::check_non_mint_output(name)?;
    archive_check(ticket)?;
    let filename = format!(".nora-archive-{}",mcp::job_id()?);
    let path = outputs.join(filename.as_str());
    // Successful create reserves this exact scratch filename. Never remove
    // a path which another operation already owned.
    let mut file = create_file(outputs,&filename)?;
    let result = build(&mut file).and_then(|_| file.sync_all().map_err(|_| "cannot sync archive output"));
    drop(file);
    let result = result.and_then(|_| {
        archive_commit(ticket)?;
        std::fs::hard_link(path.as_path(),outputs.join(name).as_path()).map_err(|_| "cannot publish archive output; file must not exist")
    });
    let _ = std::fs::remove_file(path.as_path());
    result
}


fn install(root: &Path, scratch: &Path, file: &mut File, index: &Index, name: &str, ticket: Option<&Ticket>) -> Check<String> {
    let info = check_metadata(file,index,name,ticket)?;
    let mut raw = Vec::new();
    let mut cursor = Cursor::new(index.manifest,index.manifest_bytes);
    cursor.next(file,&mut raw,TEXT_LINE)?;
    let title = header(library::source(&raw)?)?;
    let folder = format!("{}-{}",&title.name,&title.version);
    let staging = scratch.join(STAGE);
    std::fs::DirBuilder::new().mode(0o700).create(staging.as_path()).map_err(|_| "cannot create archive staging directory")?;
    let mut work = vec![0u8;WIDTH];
    for i in 0..index.count {
        let e = entry(file,index,i)?;
        let mut dest = create_file(staging.as_path(),&e.name)?;
        seek(file,e.offset)?;
        if transfer(file,&mut dest,e.bytes,&mut work,ticket)? != e.hash { return Err("archive payload checksum mismatch"); }
        dest.sync_all().map_err(|_| "cannot sync archive member")?;
    }
    let mut manifest = create_file(staging.as_path(),"MANIFEST.txt")?;
    seek(file,index.manifest)?;
    transfer(file,&mut manifest,index.manifest_bytes,&mut work,ticket)?;
    manifest.sync_all().map_err(|_| "cannot sync archive manifest")?;
    drop(manifest);
    let path = root.join(folder.as_str());
    match std::fs::symlink_metadata(path.as_path()) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {},
        _ => return Err("archive installation already exists or inaccessible"),
    }
    // Same root as the cooperative global library gate; all installers
    // honor that gate. File publications above additionally use no-replace.
    archive_commit(ticket)?;
    std::fs::rename(staging.as_path(),path.as_path()).map_err(|_| "cannot install archive directory")?;
    Ok(format!("{{{},\"directory\":{}}}",info,quoted(&folder)))
}


fn retired_directory(folder: &Path, create: bool) -> Check<()> {
    if create {
        match std::fs::DirBuilder::new().mode(0o700).create(folder) {
            Ok(())=>{},
            Err(e) if e.kind()==std::io::ErrorKind::AlreadyExists=>{},
            Err(_)=>return Err("cannot create archive retirement folder"),
        }
    }
    let meta=std::fs::symlink_metadata(folder).map_err(|_|"archive retirement folder does not exist")?;
    if !meta.file_type().is_dir() || (meta.mode() & 0o077)!=0 {
        return Err("archive retirement folder must be a private real directory");
    }
    Ok(())
}


// Enumerate only the host-scoped retirement namespace, using the same
// private real directory check as retired inspect and restore.

pub(crate) fn with_retired_catalog<T>(root: &Path, browse: impl FnOnce(&Path) -> Check<T>) -> Check<Option<T>> {
    let folder=root.join(RETIRED);
    let path=folder.as_path();
    match std::fs::symlink_metadata(path) {
        Err(e) if e.kind()==std::io::ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err("cannot inspect archive retirement folder"),
        Ok(_) => {}
    }
    retired_directory(path,false)?;
    browse(path).map(Some)
}

// Reuse the cooperative writer gate used for the rest of this root.
// Atomic same-volume rename, with no overwrite and no installed data touched.

fn archive_move(root: &Path, name: &str, restore: bool, lim: &Limits, args: &Json) -> Check<String> {
    if !args.only(&["action","name","revision"]) { return Err("unexpected archive move option"); }
    let folder=root.join(RETIRED);
    if restore { retired_directory(folder.as_path(),false)?; }
    let (source,dest)=if restore { (folder.as_path(),root) } else { (root,folder.as_path()) };
    let (mut file,size)=open_file(source,name,lim.bytes)?;
    let index=read_index(&mut file,size,lim)?;
    let mut info=Vec::new();
    let _=header_info(&mut file,&index,name,&mut info)?;
    guard_revision(&file,name,args)?;
    if !restore { retired_directory(folder.as_path(),true)?; }
    reserve_edition(dest,name,&header(library::source(&info)?)?,lim,"archive move target already exists or is inaccessible")?;
    let target=dest.join(name);
    std::fs::rename(source.join(name).as_path(),target.as_path()).map_err(|_|"cannot move archive")?;
    Ok(format!("{{\"name\":{},\"retired\":{},\"revision\":{}}}",
        quoted(name),!restore,quoted(&archive_revision(&file,name)?)))
}

// Select a bounded section from an immutable indexed pack for a flat asset
// root. Never expose the unredacted canonical rows in an MCP reply.
const SOURCE_RIGHTS: &str = ".nora-source-rights";


struct Chosen {
    member: Entry, tag: &'static str,
    existing: Option<String>, known_rights: bool,
}


struct Selection { roots: Vec<String>, items: Vec<Chosen>, bytes: u64 }

pub(crate) fn cancellable_write(args: &Json) -> bool {
    matches!(args.field("action"), Some("archive_create"|"archive_replace"|"archive_import"|"archive_export"|"archive_extract"))
}

fn archive_check(ticket: Option<&Ticket>) -> Check<()> {
    if let Some(t)=ticket { t.check()?; }
    Ok(())
}

fn archive_commit(ticket: Option<&Ticket>) -> Check<()> {
    if let Some(t)=ticket { t.commit()?; }
    Ok(())
}


fn canonical_selected(file: &mut File, index: &Index, head: &[u8], e: &Entry) -> Check<String> {
    let mut rows=manifest_rows(file,index,head,&e.name)?;
    let mut buf=Vec::new();
    let _=item(file,&mut rows,head,e,&mut buf)?;
    library::source(&buf).map(str::to_string)
}


fn selected_members(file: &mut File, index: &Index, head: &[u8], args: &Json, ticket: Option<&Ticket>) -> Check<Selection> {
    let Some(Json::Array(values))=args.get("members") else { return Err("selection needs member basenames"); };
    if values.is_empty() { return Err("selection needs at least one member"); }
    let mut names=std::collections::BTreeMap::new();
    let mut roots=Vec::with_capacity(values.len());
    for value in values {
        archive_check(ticket)?;
        let Json::String(key)=value else { return Err("selection members must be basenames"); };
        let key=key.as_str();
        let tag=library::kind(key)?;
        if !matches!(tag,"audio"|"instrument"|"effect"|"pattern") {
            return Err("select an instrument, effect, pattern or recording; use whole import for projects");
        }
        let lower=key.to_ascii_lowercase();
        if names.contains_key(&lower) { return Err("duplicate selection member"); }
        let e=look(file,index,key)?;
        roots.push(e.name.clone());
        names.insert(lower,(e,tag));
    }

    // In this edition instruments and effect presets reference recordings;
    // patterns and recordings have no imports. No project recipe or merge
    // is silently rewritten. An unexpected dependency type fails closed.
    let mut sources=std::collections::BTreeSet::new();
    for key in &roots {
        archive_check(ticket)?;
        let (e,tag)=names.get(&key.to_ascii_lowercase()).ok_or("missing selected member")?;
        let _=canonical_selected(file,index,head,e)?;
        if *tag=="audio" {
            if e.bytes>mcp::audio_container_limit(&e.name) as u64 { return Err("selected recording exceeds the existing loose codec bound"); }
            signature(file,e)?;
            continue;
        }
        if *tag=="instrument" {
            let bank=read_instrument_member(file,e,ticket)?;
            for dep in bank.sources() {
                archive_check(ticket)?;
                sources.insert(dep.to_string());
            }
            continue;
        }
        if e.bytes>library::limit(tag) as u64 { return Err("selected text exceeds Nora resource bound"); }
        seek(file,e.offset)?;
        let mut body=vec![0u8;e.bytes as usize];
        read(file,&mut body)?;
        if sum(FNV_INIT,&body)!=e.hash { return Err("selected text checksum mismatch"); }
        for dep in library::references(tag,library::source(&body)?)? {
            if !file_open::source_name(&dep) { return Err("selection dependency must be a scoped recording"); }
            sources.insert(dep);
        }
    }
    for dep in sources {
        archive_check(ticket)?;
        let lower=dep.to_ascii_lowercase();
        if let Some((e,_))=names.get(&lower) {
            if e.name!=dep { return Err("selection names must match exact case"); }
            continue;
        }
        let e=look(file,index,&dep)?;
        if e.bytes>mcp::audio_container_limit(&e.name) as u64 { return Err("selected recording exceeds the existing loose codec bound"); }
        let _=canonical_selected(file,index,head,&e)?;
        signature(file,&e)?;
        names.insert(lower,(e,"audio"));
    }

    let mut items:Vec<Chosen>=names.into_iter().map(|(_,(member,tag))|
        Chosen { member,tag,existing:None,known_rights:false }).collect();
    // Publish recordings before patterns and selected instruments/effects
    // so the first playable reference can never point at an absent leaf.
    items.sort_by_key(|item|item.tag!="audio");
    Ok(Selection { roots, items,bytes:0 })
}


fn verify_working_manifest(root: &Path, filename: &str, lim: &Limits, file: &mut File,
    index: &Index, head: &[u8], plan: &Selection, ticket: Option<&Ticket>) -> Check<()> {
    if !occupied(root.join(filename).as_path())? { return Ok(()); }
    let (ledger,len)=open_file(root,filename,lim.manifest)?;
    let mut scan=BufReader::new(ledger.take(len));
    let mut buf=Vec::new();
    if !line(&mut scan,&mut buf)? { return Err("working ledger has no header"); }
    let title=library::source(&buf)?;
    if filename=="MANIFEST.txt" { let _=header(title)?; }
    else if !title.starts_with("pack 1 ") { return Err("working legacy ledger has no valid header"); }
    let chosen:std::collections::BTreeMap<String,&Entry>=plan.items.iter()
        .map(|item|(item.member.name.to_ascii_lowercase(),&item.member)).collect();
    let mut seen=std::collections::BTreeSet::new();
    while line(&mut scan,&mut buf)? {
        archive_check(ticket)?;
        let body=library::source(&buf)?.trim();
        if body.is_empty() || body.starts_with('#') { continue; }
        let r=row(body)?;
        let folded=r.name.to_ascii_lowercase();
        if let Some(e)=chosen.get(&folded) {
            if r.name!=e.name || !seen.insert(folded) || normalized(&r)!=canonical_selected(file,index,head,e)? {
                return Err("selection conflicts with working source-rights metadata");
            }
        }
    }
    Ok(())
}


fn rights_registry(folder: &Path, create: bool) -> Check<bool> {
    if create {
        match std::fs::DirBuilder::new().mode(0o700).create(folder) {
            Ok(())=>{},
            Err(e) if e.kind()==std::io::ErrorKind::AlreadyExists=>{},
            Err(_)=>return Err("cannot create source-rights directory"),
        }
    }
    match std::fs::symlink_metadata(folder) {
        Ok(meta) if meta.file_type().is_dir() && (meta.mode()&0o077)==0=>Ok(true),
        Err(e) if e.kind()==std::io::ErrorKind::NotFound && !create=>Ok(false),
        _=>Err("source-rights directory must be a private real directory"),
    }
}

fn authority(canonical: &str, entry: &Entry) -> String {
    format!("{:016x} {}\n{}",entry.hash,entry.bytes,canonical)
}


struct SourceClaim { checksum:u64, bytes:u64, canonical:String }


fn read_source_claim(root:&Path,name:&str) -> Check<Option<SourceClaim>> {
    if !matches!(library::kind(name)?,"audio"|"instrument"|"effect"|"pattern") {
        return Err("retained rights require a scoped attached resource");
    }
    let folder=root.join(SOURCE_RIGHTS);
    if !rights_registry(folder.as_path(),false)? { return Ok(None); }
    let key=name.to_ascii_lowercase();
    if !occupied(folder.join(key.as_str()).as_path())? { return Ok(None); }
    let (mut f,n)=open_file(folder.as_path(),&key,(TEXT_LINE+64) as u64)?;
    let mut data=vec![0u8;n as usize];
    read(&mut f,&mut data)?;
    let body=library::source(&data)?;
    let (seal,canon)=body.split_once('\n').ok_or("invalid retained source-rights record")?;
    let (c,b)=seal.split_once(' ').ok_or("invalid retained source-rights record")?;
    let checksum=u64::from_str_radix(c,16).map_err(|_|"invalid retained source-rights checksum")?;
    let bytes=b.parse::<u64>().map_err(|_|"invalid retained source-rights byte count")?;
    let parsed=row(canon)?;
    if seal!=format!("{:016x} {}",checksum,bytes) || parsed.name!=name || normalized(&parsed)!=canon {
        return Err("retained source-rights canonical record does not match this member");
    }
    Ok(Some(SourceClaim{checksum,bytes,canonical:canon.to_string()}))
}

// Metadata only: the caller already measured the opened audio descriptor.
// The original raw text never leaves this interface, even when reused.

pub(crate) fn inspected_source_rights(root:&Path,name:&str,bytes:u64,checksum:u64) -> Check<String> {
    let Some(known)=read_source_claim(root,name)? else { return Ok(String::new()); };
    if known.checksum!=checksum || known.bytes!=bytes { return Ok(",\"attached_rights\":{\"state\":\"stale\"}".to_string()); }
    let r=row(&known.canonical)?;
    Ok(format!(",\"attached_rights\":{{\"state\":\"current\",\"role\":{},\"rights\":{}}}",quoted(r.role),rights(&r)))
}


fn existing_source_rights(root: &Path, basename: &str, want: &str) -> Check<bool> {
    if !occupied(root.join(basename).as_path())? { return Ok(false); }
    let (mut f,n)=open_file(root,basename,(TEXT_LINE+64) as u64)?;
    if n!=want.len() as u64 { return Err("selection source-rights record disagrees"); }
    let mut bytes=vec![0u8;want.len()];
    read(&mut f,&mut bytes)?;
    if bytes.as_slice()!=want.as_bytes() { return Err("selection source-rights record disagrees"); }
    Ok(true)
}


fn same_existing(root: &Path, file: &mut File, e: &Entry, ticket: Option<&Ticket>) -> Check<String> {
    let (mut src,len)=open_file(root,&e.name,e.bytes)?;
    if len!=e.bytes { return Err("selection has different existing bytes"); }
    let before=archive_revision(&src,&e.name)?;
    seek(file,e.offset)?;
    let mut left=e.bytes;
    let mut input=vec![0u8;WIDTH];
    let mut old=vec![0u8;WIDTH];
    let mut checksum=FNV_INIT;
    while left>0 {
        archive_check(ticket)?;
        let n=left.min(WIDTH as u64) as usize;
        read(file,&mut input[..n])?;
        read(&mut src,&mut old[..n])?;
        if input[..n]!=old[..n] { return Err("selection has different existing bytes"); }
        checksum=sum(checksum,&input[..n]);
        left-=n as u64;
    }
    if checksum!=e.hash { return Err("archive payload checksum mismatch"); }
    if archive_revision(&src,&e.name)?!=before { return Err("selection destination changed during verification"); }
    Ok(before)
}


fn prepare_selection(root: &Path, file: &mut File, index: &Index, head: &[u8], args: &Json,
    lim: &Limits, ticket: Option<&Ticket>) -> Check<Selection> {
    let mut result=selected_members(file,index,head,args,ticket)?;
    // Check folded names in one pass without a workspace entry-count cap.
    let positions:std::collections::BTreeMap<String,usize>=result.items.iter().enumerate()
        .map(|(i,item)|(item.member.name.to_ascii_lowercase(),i)).collect();
    let mut exists=std::collections::BTreeSet::new();
    for current in std::fs::read_dir(root).map_err(|_|"cannot inspect selection destination")? {
        archive_check(ticket)?;
        let entry=current.map_err(|_|"cannot read selection destination")?;
        let raw=entry.file_name();
        if let Some(name)=raw.to_str() {
            if let Some(&i)=positions.get(&name.to_ascii_lowercase()) {
                if result.items[i].member.name!=name { return Err("selection has a folded basename collision"); }
                exists.insert(i);
            }
        }
    }
    verify_working_manifest(root,"MANIFEST.txt",lim,file,index,head,&result,ticket)?;
    verify_working_manifest(root,"PACK.txt",lim,file,index,head,&result,ticket)?;
    let custody=root.join(SOURCE_RIGHTS);
    let claims=rights_registry(custody.as_path(),false)?;
    for (i,item) in result.items.iter_mut().enumerate() {
        archive_check(ticket)?;
        if claims {
            let row=canonical_selected(file,index,head,&item.member)?;
            item.known_rights=existing_source_rights(custody.as_path(),&item.member.name.to_ascii_lowercase(),
                &authority(&row,&item.member))?;
        }
        if exists.contains(&i) {
            item.existing=Some(same_existing(root,file,&item.member,ticket)?);
        } else {
            result.bytes=grow(result.bytes,item.member.bytes,lim.bytes)?;
        }
    }
    Ok(result)
}

fn plan_response(plan: &Selection, revision: &str, offset: usize, limit: usize) -> String {
    let roots:Vec<String>=plan.roots.iter().map(|n|quoted(n)).collect();
    let mut lines=Vec::new();
    let mut index=offset.min(plan.items.len());
    let end=plan.items.len().min(index.saturating_add(limit));
    while index<end {
        let entry=&plan.items[index];
        lines.push(format!("{{\"name\":{},\"kind\":{},\"bytes\":{},\"checksum\":\"{:016x}\",\"state\":{}}}",
            quoted(&entry.member.name),quoted(entry.tag),entry.member.bytes,entry.member.hash,
            quoted(if entry.existing.is_some() { "reuse" } else { "copy" })));
        index+=1;
    }
    let next=if index==plan.items.len() { "null".to_string() } else { index.to_string() };
    format!("{{\"revision\":{},\"roots\":[{}],\"count\":{},\"copy_bytes\":{},\"items\":[{}],\"next_offset\":{}}}",
        quoted(revision),roots.join(","),plan.items.len(),plan.bytes,lines.join(","),next)
}


fn transfer_selection(file: &mut File, e:&Entry, out:&mut File, ticket: Option<&Ticket>) -> Check<()> {
    seek(file,e.offset)?;
    let mut left=e.bytes;
    let mut bytes=vec![0u8;WIDTH];
    let mut checksum=FNV_INIT;
    while left>0 {
        archive_check(ticket)?;
        let n=left.min(WIDTH as u64) as usize;
        read(file,&mut bytes[..n])?;
        write(out,&bytes[..n])?;
        checksum=sum(checksum,&bytes[..n]);
        left-=n as u64;
    }
    if checksum!=e.hash { return Err("archive payload checksum mismatch"); }
    if file_open::source_name(&e.name) {
        library::validate_recording(out,&e.name,e.bytes as usize,ticket)?;
    }
    out.sync_all().map_err(|_|"cannot sync selected member")
}


struct Published { rights: bool, name: String, dev: u64, ino: u64 }


fn publish_selected(from: &Path, to: &Path, name: &str, rights: bool, ours: &mut Vec<Published>) -> Check<()> {
    let src=from.join(name);
    let dest=to.join(name);
    let identity=std::fs::symlink_metadata(src.as_path()).map_err(|_|"cannot stat staged selection")?;
    std::fs::hard_link(src.as_path(),dest.as_path()).map_err(|_|"cannot publish selection without overwrite")?;
    ours.push(Published { rights,name:name.to_string(),dev:identity.dev(),ino:identity.ino() });
    std::fs::remove_file(src.as_path()).map_err(|_|"cannot release private selection stage")
}


fn rollback_selection(root: &Path, rights: &Path, ours: &[Published]) -> Check<()> {
    let mut failed=false;
    for receipt in ours.iter().rev() {
        let place=if receipt.rights { rights } else { root };
        let path=place.join(receipt.name.as_str());
        match std::fs::symlink_metadata(path.as_path()) {
            Ok(meta) if meta.dev()==receipt.dev && meta.ino()==receipt.ino => {
                if std::fs::remove_file(path.as_path()).is_err() { failed=true; }
            },
            Err(e) if e.kind()==std::io::ErrorKind::NotFound=>{},
            _=>failed=true,
        }
    }
    if failed { Err("selection rollback requires host attention; an external writer changed the destination") } else { Ok(()) }
}


fn select_install(root: &Path, scratch: &Path, file: &mut File, index: &Index, head:&[u8],
    name: &str, args: &Json, lim: &Limits, ticket: Option<&Ticket>) -> Check<String> {
    guard_revision(file,name,args)?;
    let plan=prepare_selection(root,file,index,head,args,lim,ticket)?;
    let data=scratch.join("members");
    let staged_rights=scratch.join("rights");
    let custody=root.join(SOURCE_RIGHTS);
    for p in [data.as_path(),staged_rights.as_path()] {
        std::fs::DirBuilder::new().mode(0o700).create(p).map_err(|_|"cannot create private selection stage")?;
    }
    for item in &plan.items {
        archive_check(ticket)?;
        if item.existing.is_none() {
            let mut dest=create_file(data.as_path(),&item.member.name)?;
            transfer_selection(file,&item.member,&mut dest,ticket)?;
        }
        if !item.known_rights {
            let canonical=canonical_selected(file,index,head,&item.member)?;
            let mut claim=create_file(staged_rights.as_path(),&item.member.name.to_ascii_lowercase())?;
            write(&mut claim,authority(&canonical,&item.member).as_bytes())?;
            claim.sync_all().map_err(|_|"cannot sync selection source-rights record")?;
        }
    }

    // Recheck all existing leaves after staging. Nothing visible has been
    // written yet, including the rights directory.
    for item in &plan.items {
        archive_check(ticket)?;
        match &item.existing {
            Some(expected) => {
                let (mut live,_)=open_file(root,&item.member.name,item.member.bytes)?;
                if archive_revision(&live,&item.member.name)?.as_str()!=expected.as_str() {
                    return Err("selection destination changed before publication");
                }
                // Existing exact matches need the same codec validation, not
                // another copy or an assumption about local provenance.
                if item.tag=="audio" {
                    library::validate_recording(&mut live,&item.member.name,item.member.bytes as usize,ticket)?;
                    if archive_revision(&live,&item.member.name)?.as_str()!=expected.as_str() {
                        return Err("selection destination changed before publication");
                    }
                }
            },
            None if occupied(root.join(item.member.name.as_str()).as_path())? => {
                return Err("selection destination appeared before publication");
            },
            None => {},
        }
    }
    let (source_live,_)=open_file(root,name,lim.bytes)?;
    guard_revision(file,name,args)?;
    guard_revision(&source_live,name,args)?;
    verify_working_manifest(root,"MANIFEST.txt",lim,file,index,head,&plan,ticket)?;
    verify_working_manifest(root,"PACK.txt",lim,file,index,head,&plan,ticket)?;
    let previous=rights_registry(custody.as_path(),false)?;
    for item in &plan.items {
        archive_check(ticket)?;
        if item.known_rights {
            let canonical=canonical_selected(file,index,head,&item.member)?;
            if !previous || !existing_source_rights(custody.as_path(),&item.member.name.to_ascii_lowercase(),
                &authority(&canonical,&item.member))? {
                return Err("selection source-rights record changed before publication");
            }
        }
    }
    guard_revision(file,name,args)?;
    archive_check(ticket)?;
    archive_commit(ticket)?;

    let mut ours=Vec::new();
    let result=(|| -> Check<()> {
        if plan.items.iter().any(|item|!item.known_rights) {
            rights_registry(custody.as_path(),true)?;
        }
        for item in &plan.items {
            if !item.known_rights {
                publish_selected(staged_rights.as_path(),custody.as_path(),&item.member.name.to_ascii_lowercase(),true,&mut ours)?;
            }
        }
        for item in &plan.items {
            if item.existing.is_none() {
                publish_selected(data.as_path(),root,&item.member.name,false,&mut ours)?;
            }
        }
        Ok(())
    })();
    if let Err(error)=result {
        rollback_selection(root,custody.as_path(),&ours)?;
        if !previous { let _=std::fs::remove_dir(custody.as_path()); }
        return Err(error);
    }
    let added=plan.items.iter().filter(|item|item.existing.is_none()).count();
    let roots:Vec<String>=plan.roots.iter().map(|n|quoted(n)).collect();
    Ok(format!("{{\"archive\":{},\"roots\":[{}],\"copied\":{},\"reused\":{},\"bytes\":{},\"rights_preserved\":true}}",
        quoted(name),roots.join(","),added,plan.items.len()-added,plan.bytes))
}


pub(crate) fn run(root: &Path, outputs: &Path, scratch: Option<&Path>, args: &Json,
    action: &str, name: &str, ticket: Option<&Ticket>,
) -> Check<String> {
    archive_check(ticket)?;
    let _ = suffix(name)?;
    let lim = limits()?;
    if action == "archive_create" {
        if !args.only(&["action","name","manifest","text","version"]) { return Err("unexpected archive_create option"); }
        let edition=if args.get("version").is_none() { Edition::Declared }
            else {
                if args.get("manifest").is_none() || args.get("text").is_some() {
                    return Err("saving a newer installed edition needs manifest, not inline text");
                }
                Edition::Promote(args.field("version").ok_or("expected new archive version string")?)
            };
        return archive_create(root,scratch.ok_or("archive create requires write access")?,name,args,&lim,edition,ticket);
    }
    if matches!(action,"archive_retire"|"archive_restore") {
        let _=scratch.ok_or("archive move requires write access")?;
        return archive_move(root,name,action=="archive_restore",&lim,args);
    }
    let retired=match args.get("retired") {
        None => false,
        Some(Json::Bool(v)) if action=="archive_inspect" => *v,
        _ => return Err("retired mode is only for archive_inspect"),
    };
    let folder=root.join(RETIRED);
    let source=if retired {
        retired_directory(folder.as_path(),false)?;
        folder.as_path()
    } else { root };
    let (mut file,size) = open_file(source,name,lim.bytes)?;
    let index = read_index(&mut file,size,&lim)?;
    let mut head = Vec::new();
    let (info,notes) = header_info(&mut file,&index,name,&mut head)?;
    match action {
        "archive_replace" => {
            if !args.only(&["action","name","revision","manifest","text"]) { return Err("unexpected archive_replace option"); }
            let stage=scratch.ok_or("archive replace requires write access")?;
            guard_revision(&file,name,args)?;
            let prior=header(library::source(&head)?)?;
            archive_create(root,stage,name,args,&lim,Edition::Replace(prior.name,version_numbers(prior.version)?),ticket)
        },
        "archive_inspect" => {
            if args.get("members").is_some() {
                if !args.only(&["action","name","members","revision","offset","limit"]) {
                    return Err("unexpected selection plan option");
                }
                if args.get("revision").is_some() { guard_revision(&file,name,args)?; }
                let offset=match args.get("offset") { None=>0, _=>args.frame("offset").ok_or("expected selection offset")? };
                let limit=match args.get("limit") { None=>32, _=>args.frame("limit").ok_or("expected selection page limit")? };
                if !(1..=64).contains(&limit) { return Err("selection page limit must be 1..64"); }
                let before=archive_revision(&file,name)?;
                let plan=prepare_selection(root,&mut file,&index,&head,args,&lim,ticket)?;
                if archive_revision(&file,name)?!=before { return Err("archive changed during planning"); }
                return Ok(plan_response(&plan,&before,offset,limit));
            }
            if !args.only(&["action","name","member","retired"]) { return Err("unexpected archive_inspect option"); }
            let extra = if args.get("member").is_some() {
                let key = args.field("member").ok_or("expected member basename")?;
                let e = look(&mut file,&index,key)?;
                let mut rows = manifest_rows(&mut file,&index,&head,key)?;
                format!(",\"member\":{}",item(&mut file,&mut rows,&head,&e,&mut Vec::new())?)
            } else { String::new() };
            let archived_state=if retired { ",\"retired\":true" } else { "" };
            Ok(format!("{{{},\"bytes\":{},\"revision\":{}{}{} }}",info,size,
                quoted(&archive_revision(&file,name)?),archived_state,extra))
        },
        "archive_members" => {
            if !args.only(&["action","name","offset","limit"]) { return Err("unexpected archive_members option"); }
            let offset = if args.get("offset").is_some() { args.frame("offset").ok_or("invalid member offset")? as u64 } else { 0 };
            let n = if args.get("limit").is_some() { args.frame("limit").ok_or("invalid member limit")? as u64 } else { 32 };
            if offset > index.count || n == 0 || n > 64 { return Err("invalid member page"); }
            let mut out = String::new();
            let mut end = offset;
            if offset < index.count {
                let mut e = entry(&mut file,&index,offset)?;
                let mut rows = manifest_rows(&mut file,&index,&head,&e.name)?;
                let mut buf = Vec::new();
                while end < index.count.min(offset+n) {
                    if end != offset { e = entry(&mut file,&index,end)?; }
                    let record = item(&mut file,&mut rows,&head,&e,&mut buf)?;
                    // Never truncate a credit. The 4 KiB row bound ensures
                    // even a fully JSON-escaped first record always fits.
                    if out.len() + 1 + record.len() > 16 * 1024 { break; }
                    if !out.is_empty() { out.push(','); }
                    out.push_str(&record);
                    end += 1;
                }
            }
            let next = if end < index.count { end.to_string() } else { "null".to_string() };
            Ok(format!("{{{},\"items\":[{}],\"next_offset\":{}}}",info,out,next))
        },
        "archive_get_notes" => {
            if !args.only(&["action","name"]) { return Err("unexpected archive_get_notes option"); }
            let e = notes.ok_or("archive does not declare notes")?;
            // Only the exact manifest-bound doc, validated by header_info.
            // Keep untrusted Markdown inert and publish no local output.
            let mut body = vec![0u8;e.bytes as usize];
            seek(&mut file,e.offset)?;
            read(&mut file,&mut body)?;
            if sum(FNV_INIT,&body) != e.hash { return Err("archive notes checksum mismatch"); }
            let text = library::source(&body)?;
            Ok(format!("{{\"name\":{},\"bytes\":{},\"text\":{}}}",quoted(&e.name),e.bytes,quoted(text)))
        },
        "archive_extract" => {
            if !args.only(&["action","name","member"]) { return Err("unexpected archive_extract option"); }
            let key = args.field("member").ok_or("expected member basename")?;
            let e = look(&mut file,&index,key)?;
            let mut rows = manifest_rows(&mut file,&index,&head,key)?;
            let receipt = item(&mut file,&mut rows,&head,&e,&mut Vec::new())?;
            publish_file(outputs,&e.name,ticket,|out| {
                seek(&mut file,e.offset)?;
                let mut work=vec![0u8;WIDTH];
                if transfer(&mut file,out,e.bytes,&mut work,ticket)? != e.hash { return Err("archive payload checksum mismatch"); }
                Ok(())
            })?;
            Ok(receipt)
        },
        "archive_export" => {
            if !args.only(&["action","name"]) { return Err("unexpected archive_export option"); }
            let _ = check_metadata(&mut file,&index,name,ticket)?;
            // Validate in the same streaming pass that writes the copy.
            // Entries are contiguous because check_metadata verified them.
            publish_file(outputs,name,ticket,|out| {
                write(out,MAGIC)?;
                let mut buf=vec![0u8;WIDTH];
                for i in 0..index.count {
                    let e=entry(&mut file,&index,i)?;
                    seek(&mut file,e.offset)?;
                    if transfer(&mut file,out,e.bytes,&mut buf,ticket)? != e.hash { return Err("archive payload checksum mismatch"); }
                }
                seek(&mut file,index.manifest)?;
                transfer(&mut file,out,size-index.manifest,&mut buf,ticket)?;
                Ok(())
            })?;
            Ok(format!("{{{},\"bytes\":{},\"archive\":{}}}",info,size,quoted(name)))
        },
        "archive_import" => {
            let stage=scratch.ok_or("archive import requires write access")?;
            if args.get("members").is_some() {
                if !args.only(&["action","name","members","revision"]) { return Err("unexpected selected import option"); }
                return select_install(root,stage,&mut file,&index,&head,name,args,&lim,ticket);
            }
            if !args.only(&["action","name"]) { return Err("unexpected archive_import option"); }
            install(root,stage,&mut file,&index,name,ticket)
        },
        _ => Err("unknown archive action"),
    }
}

#[cfg(test)]
mod cancellation_tests {
    use super::*;
    use crate::mcp_queue::{Class, Queue, Submit};

    struct TempDir(std::path::PathBuf);
    impl TempDir {
        fn new() -> Self {
            let path=std::env::temp_dir().join(format!("nora-archive-cancel-{}",mcp::job_id().unwrap()));
            std::fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for TempDir {
        fn drop(&mut self) { let _=std::fs::remove_dir_all(&self.0); }
    }

    #[test]
    fn cancellation_after_staging_cannot_publish_output() {
        let root=TempDir::new();
        let queue=Queue::new();
        assert!(matches!(queue.submit("1",b"",Class::Barrier),Submit::Accepted));
        let job=queue.take(false).unwrap();
        let result=publish_file(&root.0,"example.norp",Some(&job.ticket),|out| {
            write(out,b"staged bytes")?;
            queue.cancel("1");
            Ok(())
        });
        assert_eq!(result,Err(crate::mcp_queue::CANCELLED));
        assert_eq!(std::fs::read_dir(&root.0).unwrap().count(),0);
    }

    #[test]
    fn cancellation_before_transfer_cannot_write_blocks() {
        let root=TempDir::new();
        std::fs::write(root.0.join("source"),[42;1024]).unwrap();
        let mut input=File::open(root.0.join("source")).unwrap();
        let mut dest=create_file(&root.0,"stage").unwrap();
        let queue=Queue::new();
        assert!(matches!(queue.submit("1",b"",Class::Barrier),Submit::Accepted));
        let job=queue.take(false).unwrap();
        queue.cancel("1");
        assert_eq!(transfer(&mut input,&mut dest,1024,&mut [0;64],Some(&job.ticket)),
            Err(crate::mcp_queue::CANCELLED));
        assert_eq!(dest.metadata().unwrap().len(),0);
    }

    #[test]
    fn cancellation_after_publication_keeps_committed_output() {
        let root=TempDir::new();
        let queue=Queue::new();
        assert!(matches!(queue.submit("1",b"",Class::Barrier),Submit::Accepted));
        let job=queue.take(false).unwrap();
        publish_file(&root.0,"example.norp",Some(&job.ticket),|out|write(out,b"committed")).unwrap();
        queue.cancel("1");
        assert!(job.ticket.check().is_ok());
        assert_eq!(std::fs::read(root.0.join("example.norp")).unwrap(),b"committed");
        assert_eq!(std::fs::read_dir(&root.0).unwrap().count(),1);
    }

    #[test]
    fn all_streamed_writes_defer_the_initial_commit() {
        for action in ["archive_create","archive_replace","archive_import","archive_export","archive_extract"] {
            let args=Json::Object(vec![("action".into(),Json::String(action.into()))]);
            assert!(cancellable_write(&args),"{action}");
        }
        for action in ["archive_retire","archive_restore","archive_inspect","archive_members","archive_get_notes"] {
            let args=Json::Object(vec![("action".into(),Json::String(action.into()))]);
            assert!(!cancellable_write(&args),"{action}");
        }
    }
}
