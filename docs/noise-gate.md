# Gate a deliberate pulse or a noisy gap

A gate lowers a signal when its level is below a threshold. It does not
identify background sounds or remove them while the gate is open. A quiet
guitar note or an intended decay can be below the threshold, too. When
specific edits must preserve those parts, edit the known gaps with a gain
curve instead.

```text
effect Return gate -42 -48 96 720 1600 200 key=Key
```

The fields are the opening and closing levels in dBFS, followed by the
attack, hold, and release in mix frames, then the gain floor in thousandths.
The closing level may be lower than the opening level to prevent rapid
flapping. The gate starts at its floor. At or above the opening level it
moves toward unity. Once open, it stays open through the stated number of
consecutive frames below the closing level, and starts closing on the next
one. A crossing during a fade reverses from the reached gain. The first
fade step counts as one frame, and the last reaches the exact target.
Zero attack or release means an immediate change. Choose a short fade
instead of zero if an immediate change produces a click.

`key=Key` uses the existing key bus instead of the input of the gate. The
louder absolute value of the two channels drives both channels together.
Without a key, it measures the signal at the gate in the current rack.
Use the key to open a separate room or texture return when a hit occurs.
The key and other buses are not turned down. No lookahead or extra render
is needed. A floor of 0 closes to silence; 200 lets 20% of the signal
through when closed. A valid floor of 1000 leaves the signal unchanged.

Use the same arguments inside a reusable `.nore` without `effect Return`:

```text
effect 1
macro Floor 200 0 1000
gate -42 -48 96 720 1600 $Floor key=Key
```

The containing recipe must define the key bus. Normal graph checks apply:
a single bus cannot listen to two different keys, or depend on its own
output. A gate adds no samples and keeps its state across render blocks.
