# Shape one note without changing its neighbors

Use amp= to change the loudness of one held note over time. Values are in
thousandths: 1000 is unchanged, 500 halves the signal. Positions are relative
to the authored note duration, not the session clock.

    note Tone 2400 69 96 duration=48000 bend=0:0,60:18,100:0 amp=0:1000,20:1000,50:650,80:1100,100:850

The same contour can travel with a reusable .norn pattern. Transposing or
moving the note keeps its shape. Changing its length fits the curve to the
new length, including tempo changes. Both bend= and amp= can be present.

    pattern 1 480
    note 0 69 96 1920 bend=0:0,60:18,100:0 amp=0:1000,20:1000,100:850

Start the contour at zero, then increase positions to at most 100 percent
(up to four decimals). If points round to the same rendered frame, the later
point wins. The final value holds. If a held sound is released or choked
early, its release retains the value reached at that frame. An amp curve
does not change the instrument's natural release, pitch, sample choice or
timbre. It also does not normalize or clip the note: peak envelope value
times existing note gain must stay within the standard mixed note gain limit.
The added shape is exact identity if every value is 1000.

Use the existing nora_library create and read_events actions. A page includes
an optional amps list [event_index, exact_contour] only for notes with a curve.
The current patch and transform actions preserve the existing contour text
by event identity. When auditioning a new contour, render the actual recipe
and include the overlapping performance; the note's own curve never changes
some other note on the same bus. Use existing bus gain if the entire bus is
what needs to change.
