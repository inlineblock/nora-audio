# Reuse an effect rack with different automation

**Compatibility:** Typed curve bindings are available through the native Nora CLI and MCP. Nora Studio does not yet support this rack syntax.

A .nore rack can require a recipe curve. Declare the input beside any
numeric controls and use $NAME in an existing named curve field:

~~~text
effect 1
macro Wet 700 0 1000
curve_macro Motion
lowpass 760 0.707 5400 cutoff_curve=$Motion
phaser 430 1740 713 $Wet 90 wet_curve=$Motion
~~~

Name the automation before using the rack. This recipe applies the same
preset to two tracks, with separate shapes and wet levels:

~~~text
mix 48000 42000
bus Verse master
bus Reply master
clock 480
tempo 0 120
curve Opens unit=tick 0:0 240:0 480:1000 640:1000
curve Closes 0:1000 16000:1000 28000:0
effect Verse preset Motion.nore Motion=Opens Wet=700
effect Reply preset Motion.nore Motion=Closes Wet=520
~~~

The same required input can feed several stages. Existing reference fields
are supported: gain_curve, width curve=, lowpass cutoff_curve=, and
phaser or moddelay wet_curve=. The selected curve keeps its existing
effect-specific value rules. Beat anchors still resolve to mix frames.
Assign every required curve input once per use. A curve input does not
replace a number, bus name, filename, or timing argument. Literal curve
names and numeric controls still work unchanged. Inspect lists required
inputs under curve_macros; these are recipe curve names, not file dependencies.
