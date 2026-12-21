# Nora Studio

Nora’s media-free, read-only browser viewer. The Studio software uses
the [MIT license](LICENSE), with the same Inlineblock contributors
copyright as the [Nora engine](../LICENSE).

## Open without Sites

From this directory, serve the static files (loopback only):

    python3 -m http.server 4176 --bind 127.0.0.1 --directory dist

Open http://127.0.0.1:4176/ in a browser. No package install, build, backend,
ChatGPT sign-in, network storage, remote fonts/scripts or telemetry is
required. Use an HTTP static server with .mjs JavaScript MIME rather than
double-clicking index.html. To deploy elsewhere, serve only dist/ from
any HTTP(S) static host. A locally opened project never gets uploaded.

## Try a project

Use Open or drag in a .norie project, an indexed .norp pack, a .nora recipe,
or supported Nora library resources. An indexed project can carry an
exact, local, seekable audio render; a loose recipe requires a separate
render. License declarations and notes are read from the project when
present. The viewer does not replace Nora's native mix engine. Generated
instrument audition is a browser preview, not native output. PCM/FLAC
playback depends on browser codec support.

No demo music, instrument recordings, project archives, private fixtures,
or deployment credentials are included. The hosted listening site keeps
its demos under separately scoped permissions. An empty demo catalog
supports local files without requiring existing hosted assets.

The matching Nora engine source provides a completely original Clock
Study project generator. Run examples/make_clock_study_project.py as
documented in that source, then open Clock-Study.norie. The browser
displays the arrangement and plays the actual provided native master.

## Verify

Run node --test with Node.js 22 or newer. No dependencies are installed.
Optional: set NORA_VIEWER_PROJECT to your own generated Clock-Study.norie
to test a real native round trip. The standard test suite builds entirely
synthetic in-memory inputs, including a logical 4+ GiB archive.

The Studio uses no bundled third-party runtime packages. See the
[Nora build and runtime notices](../docs/install.md) for packaged native
executables. User-opened or separately hosted audio and project files keep
their own rights and are not included in the source license.
