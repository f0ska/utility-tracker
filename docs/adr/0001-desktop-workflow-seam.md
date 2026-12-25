# ADR-0001: One desktop workflow seam for GTK and Qt

## Status

Accepted. Amended by ADR-0004 on layout ownership and navigation.

## Context

GTK currently owns workflow knowledge such as form parsing, command assembly,
confirmation policy, error mapping and refresh decisions. Adding Qt against
the same low-level application methods would duplicate that knowledge.

We considered a generic request/command dispatcher, retaining the broad
application facade, and an intent-oriented desktop workflow module.

## Decision

GTK and Qt will use one framework-neutral `DesktopWorkflow` seam with explicit
typed methods for user workflows.

The workflow accepts raw form text, returns presentation-ready typed models,
maps expected failures to typed field-aware errors, owns desktop time and
confirmation policy, and returns refresh/navigation effects after mutations.
Risky confirmations use opaque single-use tokens bound to the reviewed
operation.

Toolkit-specific layout, widgets, clipboard access, file choosers and physical
file writes remain in the UI adapters.

Migration will proceed by vertical tracer slices. After each GTK workflow is
switched, the corresponding old application interface is removed rather than
kept as a permanent forwarding layer.

## Consequences

- GTK and Qt share workflow behavior and validation.
- The desktop workflow interface becomes the primary test surface.
- Screen models intentionally encode this product's desktop semantics.
- Temporary mixed usage exists while tracer slices are migrated.
- The current broad application facade is deleted after the last slice.
