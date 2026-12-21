// One descriptor-backed planner and master encoder. Callers own pathname
// authority and publication; neither API maps the other's paths or rules.
use crate::{audio, cli, effects, master, mcp, preflight, recipe, stream, wave};
use std::fs::File;
use std::path::Path;
use std::io::{Read, Seek, SeekFrom, Write};


pub(crate) struct Opened { pub file: File, pub length: usize, pub flac: bool }


pub(crate) fn read_at(file: &mut std::fs::File, offset: usize, bytes: &mut [u8], budget: &mut usize) -> Result<(), &'static str> {
    if bytes.len() > *budget { return Err("asset or cumulative job input exceeds byte limit"); }
    *budget -= bytes.len();
    file.seek(SeekFrom::Start(offset as u64)).map_err(|_| "cannot seek WAV")?;
    file.read_exact(bytes).map_err(|_| "truncated WAV")
}

// Only header probing until canonical planning is admitted, plus bounded
// cache for existing tiny WAVs. An opened descriptor (not name) owns media.

pub(crate) fn plan(
    script: &recipe::Recipe, assets:&Path, limits: &preflight::Limits, keep: bool,
    mut open: impl FnMut(&str) -> Result<Opened, &'static str>,
    check: &impl Fn() -> Result<(), &'static str>,
) -> Result<(preflight::Plan,Vec<stream::Source>),recipe::Diagnostic> {
    use stream::Source;
    let mut sources = Vec::new();
    // Typed synthesis dependencies always keep scoped admission, even
    // when trusted CLI PCM sources have a larger descriptor budget.
    let job_limit=crate::render_budget::job_limit().map_err(|reason|recipe::Diagnostic::new(0,"work",reason))?;
    let tables=crate::wavetable_source::Bank::collect(script,assets,mcp::MAX_INPUT,mcp::MAX_JOB_INPUT,
        limits.decoded_bytes,job_limit/4,None,check)?;
    let plan = preflight::prepare(script,limits,tables,job_limit,check,|name,left,resident|{
        check()?;
        let Opened { mut file,length,flac } = open(name)?;
        let version = stream::version(&file)?;
        if flac {
            if length > *left { return Err("asset or cumulative job input exceeds byte limit"); }
            let layout = mcp::read_flac_layout(&mut file,length)?;
            let info = preflight::AssetLayout::flac(&layout,length);
            if keep { sources.push(Source::Flac { file,layout,length,version,index:None }); }
            Ok(info)
        } else {
            let layout = mcp::read_layout(&mut file,length,left)?;
            let info = preflight::AssetLayout::wav(&layout);
            if keep {
                if info.window_width==0 {
                    let mut remaining = *left;
                    let clip = mcp::read_clip(&mut file,&layout,0,layout.frames(),&mut remaining,resident,false)?;
                    sources.push(Source::Cached(clip));
                } else {
                    sources.push(Source::Wave { file,layout,version });
                }
            }
            Ok(info)
        }
    })?;
    Ok((plan,sources))
}


pub(crate) fn write(
    file: &mut File, script: &recipe::Recipe, plan: preflight::Plan, mut sources: Vec<stream::Source>,
    options: &cli::ExportOptions, check: &impl Fn()->Result<(),&'static str>,
) -> Result<String,&'static str> {
    check()?;
    let mut output = master::StreamEncoder::new(script.rate,script.frames,options.format,options.channels,
        |bytes| file.write_all(bytes).map_err(|_| "cannot write stream header"))?;
    stream::render(script,plan,&mut sources,effects::MAX_BLOCK_FRAMES,||check(),
        |frames| output.push(frames,|bytes| file.write_all(bytes).map_err(|_| "cannot write stream block")))?;
    check()?;
    output.finish(|bytes|file.write_all(bytes).map_err(|_|"cannot finish stream WAV"))?;
    file.sync_data().map_err(|_| "cannot persist stream WAV; check output space")?;
    check()?;
    if matches!(&options.format,wave::Format::Pcm16) {
        let info=audio::Audio { sample_rate:script.rate,channels:options.channels.count(),samples:Vec::new() };
        Ok(cli::stats_json(&info,&output.pcm,true))
    } else {
        Ok(cli::master_stats_json(script.rate,options.channels.count(),script.frames,
            master::format_name(&options.format),&output.wide))
    }
}
