# Native source input limits and agent isolation

The explicit local CLI remains a trusted file interface. Its positional recipe
is read from one bounded, opened regular descriptor. Relative paths, explicit
absolute paths and links to regular files still work. The limit is the same
16 MiB metadata envelope used for streaming plans; scoped MCP inline and
file-backed recipes retain their separate, smaller request limits. Rejected
source inputs never begin staging an output.

The full bank of opened instrument declarations in one recipe now uses that
same source-byte allowance, separate from the retained instrument map memory
budget. Whitespace and comments count. Playing a declared alias again uses
its already loaded map, while separately declared aliases keep independent
round-robin and choke state and count their actual reads. A single legitimately
large map still fits the existing per-map limit. Archive retention and scoped
instrument metadata inspection do not use the render bank's allowance.

MCP path validation and the default read-only asset setting are application
policies, not an operating-system sandbox. Launch agents with only the project
input and dedicated output roots exposed, asset writes off unless intended,
host-enforced CPU, memory, time and storage limits, and no inherited secrets
or network access when those are unnecessary. Do not run trusted-path CLI
commands on unreviewed projects outside an equivalent host boundary.
