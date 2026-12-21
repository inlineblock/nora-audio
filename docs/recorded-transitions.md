# Place a recorded note transition

Use this when you already have one recording of a performer moving
between two notes. It places the whole recorded turn as one clip. It
does not connect separately recorded notes or infer legato from overlap.

The instrument owns the ordered pair, scoped audio filename, source
sample rate and three source-frame positions:

~~~text
instrument 1
transition 53 54 Turn.wav 44100 0 2191 112375
~~~

The fields are FROM MIDI, TO MIDI, FILE, RATE, IN, ARRIVAL and OUT.
Choose an arrival marker in the captured performance. IN is included;
OUT is excluded. The marker must lie strictly inside the clip.
A transition-only instrument file is valid. If it also has sample zones,
ordinary notes still use those zones and their existing take order.

Choose the pair explicitly in a recipe and place its source marker
at a frame, an existing @cue, or a tick on its existing score clock:

~~~text
mix 44100 180000
bus Lead master
instrument Reed Reed.nori
clock 480
tempo 0 90
transition Reed 53 54 tick=960 1000 0 0 bus=Lead
~~~

The final options are the same gain, pan and fade as for a layer. Nora
starts the clip early enough to put its marker at the authored arrival.
On a different mix rate, it uses normal clip resampling and puts the
marker at the first output frame at or after its source-relative time.
If that frame is outside the rendered clip, choose an earlier marker.
The declared source rate must match the opened recording.

Reverse motion requires its own recorded pair. A missing pair, a
start before frame zero, or a range outside the source is an error.
The selected clip does not pitch-shift, change length, replace other
notes or advance round robin. Sweep can vary gain, pan and fades, but
cannot change its computed start or authored crop. Use a different
arrival in the recipe to move it. Include the source recording and
its rights when packaging the instrument.
