# Select a recorded note arrangement for one section

A take is a reusable note pattern, not rendered audio and not a second copy
of the song. A section binds alternative patterns to a normal pattern
placement. Declare the takes and one selection before placing the section:

```text
section MiddleReply ppq=480 tick=15360 end_tick=19200
take MiddleReply Straight Straight.norn
take MiddleReply Bright Bright.norn
select MiddleReply Straight
pattern Lead take=MiddleReply 0 104 bus=Keys
```

The placement uses the existing instrument alias, clock, origin and mix
bus. Only the pattern file changes. The example retains start frame zero
and 104 BPM. An ordinary tick=N placement keeps its existing song clock
instead. The section's PPQ and tick limits are local to the pattern's
placement origin, not a new timing origin. Each take uses that PPQ.
Keep the authored note ticks when splitting a pattern into shared and
selected files; do not subtract the section start.
Every selected note must begin inside the span and its gate must end
within it (an end at the boundary is allowed). A section needs at least
one take, exactly one explicit selection, and exactly one placement.
Other placements and overlapping sections on other lanes are not changed.
Track routing, sample choice, effect state and master output use the ordinary
renderer. Natural voice/effect tails are not truncated. Changing a take can
change later state in the same instrument or effects; this is not a promise
that other time ranges always have identical audio.

The chosen name is saved in the song's exact source. There is no render-time
override or default first take. To change it, read the current song and its
revision using `nora_library`. Change the single `select` row and use normal
revision-guarded `replace`; then preflight and render the named recipe. An
old revision cannot replace newer work. For an audition that must not
change the saved selection, render an isolated copy of the recipe. To revert,
use the latest revision to explicitly select the earlier take again.

Keep every declared take file in the same portable project, with its
existing rights. The archive collector includes inactive files too; native
preflight/render only plan the selected pattern. An embedded playback master
does not change when a recipe is edited. After changing a selection, render
the selected recipe, replace the old playback WAV with the returned artifact,
and save the new edition. For a Nora-generated master, use the optional
[cold master check](verify-generated-master.md) to verify the published
archive. Nora also accepts an externally supplied master; its presence does
not prove the audio came from the selected recipe.
When a project is reopened, its saved selection is what renders. This
version selects reusable note patterns, not entire multisong playlists or
alternate rendered audio clips.
