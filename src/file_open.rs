// POSIX open flag values are ABI-specific, not portable integers. Rattle's
// native target is x86-64 Linux; host projections use the same source with
// their own standard-library OS value. Fail before open on any other ABI.
pub(crate) fn read_flags(follow_symlinks: bool) -> Result<i32, &'static str> {
    let (nonblock, nofollow) = match (std::env::consts::OS, std::env::consts::ARCH) {
        ("linux", "x86_64") => (0x0800, 0x20000),
        ("macos", "aarch64") | ("macos", "x86_64") => (0x0004, 0x0100),
        _ => return Err("audio input open flags unavailable on this platform"),
    };
    Ok(if follow_symlinks { nonblock } else { nonblock | nofollow })
}

// Only lower-case extensions and portable, single-component source names
// are admitted at the MCP boundary. Output publication remains WAV-only.
pub(crate) fn instrument_name(name: &str) -> bool { scoped_name(name, ".nori") }
pub(crate) fn wav_name(name: &str) -> bool { scoped_name(name, ".wav") }
pub(crate) fn flac_name(name: &str) -> bool { scoped_name(name, ".flac") }
pub(crate) fn source_name(name: &str) -> bool { wav_name(name) || flac_name(name) }

// Only artifact minting can publish WAVs in this namespace. Compare ASCII
// case independently of the host filesystem's basename comparison policy.
pub(crate) const RENDER_PREFIX: &str = "nora-render-";
pub(crate) fn check_non_mint_output(name: &str) -> Result<(), &'static str> {
    if let Some((stem, ext)) = name.rsplit_once('.') {
        if ext.eq_ignore_ascii_case("wav") &&
            stem.get(..RENDER_PREFIX.len()).map_or(false, |p| p.eq_ignore_ascii_case(RENDER_PREFIX)) {
            return Err("output uses a reserved render prefix");
        }
    }
    Ok(())
}

pub(crate) fn scoped_name(name: &str, extension: &str) -> bool {
    if name.len() > 96 || name.len() <= extension.len() || !name.ends_with(extension) { return false; }
    let bytes = name.as_bytes();
    bytes[0].is_ascii_alphanumeric()
        && bytes.iter().all(|b| b.is_ascii_alphanumeric() || matches!(*b, b'_' | b'-' | b'.'))
}

// Ordinary artifacts have one link. Named renders deliberately have two;
// only admit the second link when both regular names are inside this trusted
// output directory. This slow path scans directory entries only for nlink=2;
// ordinary one-name renders need no scan. The existing output-discovery bound
// also bounds this scan, failing closed for very large output directories.
pub(crate) fn check_artifact_alias(root: &std::path::Path, name: &str,
        file: &std::fs::File, before: &std::fs::Metadata) -> Result<(), &'static str> {
    use std::os::unix::fs::MetadataExt;
    if before.nlink() == 1 { return Ok(()); }
    if before.nlink() != 2 { return Err("artifact has unexpected links"); }
    let stamp = |m: &std::fs::Metadata| (m.dev(), m.ino(), m.nlink(), m.len(),
        m.mtime(), m.mtime_nsec(), m.ctime(), m.ctime_nsec());
    let mut found = false;
    for (i, entry) in std::fs::read_dir(root).map_err(|_| "cannot verify artifact alias")?.enumerate() {
        if i >= 16_384 { return Err("artifact alias discovery limit exceeded"); }
        let entry = entry.map_err(|_| "cannot verify artifact alias")?;
        let label = entry.file_name();
        let Some(label) = label.to_str() else { continue; };
        if label.eq_ignore_ascii_case(name) || !wav_name(label) || check_non_mint_output(label).is_err() {
            continue;
        }
        let meta = std::fs::symlink_metadata(entry.path()).map_err(|_| "artifact directory changed")?;
        if meta.file_type().is_file() && stamp(&meta) == stamp(before) {
            found = true;
            break;
        }
    }
    if !found { return Err("artifact alias must be inside output directory"); }
    let after = file.metadata().map_err(|_| "cannot recheck artifact")?;
    let path = std::fs::symlink_metadata(root.join(name)).map_err(|_| "artifact changed before processing")?;
    if !after.file_type().is_file() || !path.file_type().is_file() ||
       stamp(&after) != stamp(before) || stamp(&path) != stamp(before) {
        return Err("artifact changed before processing");
    }
    Ok(())
}
