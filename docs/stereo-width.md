# Keep the center and shape the stereo spread

`width 1000` keeps the stereo signal as-is. `width 0` gives both channels the same mono midpoint. Smaller values narrow the recording; values above 1000 increase the stereo difference without moving the center. Use the normal recipe time curve to change width smoothly across a cue:

~~~text
curve Approach 0:420 16735:420 41621:1000 115040:1000
effect Crowd width curve=Approach
~~~

This is not panning, a distance simulation, or a delay. The stage changes the difference between left and right, not the common signal. A dual-mono source will not acquire stereo information. Wide settings can raise an individual channel peak, so leave headroom and check the mix. In mono, a width setting does not change the intended center. Output rounding still applies.

The same command works in a .nore rack. Static width accepts an existing numeric macro; a literal `width curve=Approach` refers to the host recipe and appears in `width_curves` on inspection. Width uses the existing 0–4000 scalar domain, inserts no extra delay, and needs no audio copies.

The same named width curve can use `unit=tick` with an authored score clock.
Beat anchor frames are resolved first; the spread moves linearly in frames between those anchors.
