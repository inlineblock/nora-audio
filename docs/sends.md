# Post-rack sends

Use a send to feed a shared effect without replacing a track's normal route.
For example, send Guitar and Keys to one Echo bus, and keep each dry track
on its usual route to master:

    mix 48000 192000
    bus Guitar master
    bus Keys master
    bus Echo master
    layer guitar.wav 0 1000 0 0 bus=Guitar
    layer keys.wav 0 1000 0 0 bus=Keys
    effect Guitar drive 10 -8 650
    curve GuitarFeed 0:0 24000:0 36000:210 112000:210 128000:0
    send Guitar Echo 1000 curve=GuitarFeed
    send Keys Echo 180
    effect Echo delay 3600 5400

Each send reads its source bus after that bus's effects and before its normal
output. The return bus sums its inputs before applying its own effects.
Selecting the source bus as a stem preserves its dry path: changing a send
changes the return and master, not what the source stem receives. A compressor
key is separate and does not add the key bus's audio to the output.

## Syntax and bounds

    send SOURCE RETURN GAIN_MILLI [curve=NAME]

- Define both buses and the optional curve before the send. The control points
  are at mix frames, not source samples, and their values are 0 to 1000.
- The fixed gain is 0 to 4000 thousandths of unity. The optional curve
  multiplies that gain. An all-zero setting performs no active send work.
- Do not send from master, to the source itself, to its normal output bus, or
  twice from the same source to the same return. An active route cannot form
  a loop through another send, normal bus routing, or a sidechain dependency.
- Sends use normal recipe validation, graph work limits, and checked summing.
  The same dry signal can reach the master through several paths, so leave
  headroom at the return and master when using high send gains.
- Use the existing render, selected stems, and effect presets. A mapped send
  does not require rendering and re-importing an intermediate file. It does
  not add a second render route for CLI or MCP.

Use preflight to check routing before render. For comparison, set a send to
zero while preserving the primary route and the return's other inputs.
