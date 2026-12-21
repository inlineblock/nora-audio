# Trusted process work limits for long streamed renders

Default unchanged: no new configuration is required; the same 8,000,000,000
weighted units per streaming render and the same one/two render workers apply.
Default aggregate reservation is 16,000,000,000, the upper bound already
implied by two workers each executing one default job. Default has no new
elapsed deadline, and default successful preflight JSON is unchanged.

A trusted launcher can set NORA_STREAM_RENDER_LIMITS to
JOB_UNITS:PROCESS_UNITS:DEADLINE_MS (positive decimal integers; job cannot
exceed process). This is process startup configuration, not a recipe or an
MCP argument. A configured launcher should choose caps from validated hardware
and workload evidence; invalid configuration fails before MCP starts.
The policy is the same for CLI eval, MCP streamed eval including selected
stems, preflight and validation of saved recipe text. Batch and sweep retain
their separate bounded dense session, not an extended rendering route.

The planning unit total is graph stage/route work + 4 × frame visits +
resampler work + 4 × synthesis work + note amplitude work. It is a
deterministic upper scheduling estimate in engine units, not CPU seconds.
Individual room convolution/work budgets, frame and event limits, effect
state/input/decoded audio/FLAC limits, stem and output format geometry,
and scoped asset/output guards remain in force. The plan itself is bounded
by the existing source/metadata limits, and loaded PCM windows are still
bounded. Successful configured preflight adds total and host policy fields.

An exact weight is reserved atomically before output staging and held
through completion or disposal, then released on every return path. If a
second request would exceed aggregate capacity, it receives a bounded
ordinary refusal; it is neither silently retried nor placed in a new
queue. The existing queue capacity, worker count, pending cancel, name
ordering, mutation fences, publication and artifact ownership are unchanged.
Preflight and source validation estimate the work but do not reserve
execution capacity. Immutable inputs are emitted once through the one
canonical master/stem pipeline, without chunks or recombination.

The configured elapsed deadline runs within the operation (after scoped
recipe source retrieval on MCP, not during queue wait), and is checked at
the render/validation boundaries. It is cooperative, not asynchronous
termination of kernel file sync or a hard OS resource limit. Explicit
cancellation still uses the existing ticket and no publication once seen
before the existing commit fence. A late cancellation cannot undo a
published output. A shared host still needs process-count and disk/CPU
quotas across processes and must not let untrusted clients choose or
change the launcher environment. The aggregate bound is in-flight work,
not cumulative CPU usage or an access-control sandbox.

Ability to fit a resource estimate is not a measured wall time or musical
result. On authorized tests record committed PCM/file digests, output bytes,
wall and CPU separately, and on multiworker tests sample RSS across active
PIDs. If the independent disk or room limit rejects, do not widen that
limit or change the song to make this feature appear successful.

Cancellation remains cooperative even with a configured deadline: checks span
bus graph construction and graph order, typed-bank declaration traversal,
per-layer/source planning, bounded schedule expansion and both schedule sorts.
The existing bounded recipe parser and individual sort/syscall do not poll
mid-operation. MCP preflight remains on its normal metadata worker; it can
finish or stop at a planning boundary, not leap past a preceding exclusive
mutation. Recipe library create/replace is already precommitted by the
ordinary library job class before validation; no new user-cancellation
promise is made for that operation. Validation's elapsed deadline can
still refuse before the normal source publication, preserving any old
file/version and removing the normal temporary transaction state.

The acceptance protocol uses exact small limit/limit+one, unchanged data
and old policy metadata, and pure expired deadline and RAII unit checks.
If separately allocated a real deadline proof, use the existing original
short musical reference, a configured time shorter than its measured
completion on the same machine, and assert no new artifact/alias, no old
resource revision change, no stage after normal cleanup; a tiny subsequent
valid render must still be admitted. Do not manufacture a workload or
assert a portable exact millisecond cutoff. Plan an output size negative
at 2 GiB using metadata only, without opening any stem files.
