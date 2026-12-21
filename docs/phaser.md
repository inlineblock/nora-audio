# Phaser

A phaser combines dry audio with a phase-shifted copy. The hollow
notches move as the corner changes. It is not a chorus, a pitch shift,
or another feedback delay.

    effect Keys phaser 430 1740 713 690 90

The numbers are low and high corner frequencies in Hz, rate in
millihertz (713 = 0.713 Hz), wet amount in thousandths, and right
channel phase offset in degrees. Use the same corner twice for a
stationary notch, and use 0 degrees to give both channels the same
motion. The input's channels stay separate. Valid corners are 10 Hz
through 45% of the mix rate. The stage uses four all-pass sections,
with no added delay buffer, and does not act as a limiter.

To move only the wet amount, define a normal recipe curve before use:

    curve Motion 0:0 6144:0 22000:800 38200:800 50000:0
    effect Keys phaser 430 1740 713 690 90 wet_curve=Motion

The curve is measured in mix frames and multiplies the stage's wet amount.
A dry span passes audio through unchanged, but the four filters keep
running so they do not restart when the wet sound returns. An all-zero
setting has no active phaser state. Re-rendering starts from the same
sample clock and zero filter state.

To reuse it, store the same stage in a .nore file and put a numeric
macro in the wet field, for example:

    effect 1
    macro wet 690 0 1000
    phaser 430 1740 713 $wet 90 wet_curve=Motion

The named curve belongs to the recipe, not the preset. Inspecting the
preset lists that dependency. The same preset works in the existing
effect chain, both from CLI and from MCP. For a small set of mixed
comparison recipes, use the existing batch render with alternate
macro values; there is no new dedicated phaser tool.

## Verify with generated audio

Run `NORA=/path/to/nora python3 tools/test_phaser.py`. The generated
fixture tests stereo motion, exact dry spans, preserved filter state,
and equality between preset, CLI and MCP rendering. It is a numerical
check, not a listening recommendation.
