# ADR-0004: Shared screens and navigation for GTK and Qt

## Status

Accepted. Amends ADR-0001.

## Context

ADR-0001 shares workflows between GTK and Qt and leaves layout to each UI
adapter. Household, catalogue and settings screens were therefore written for
each toolkit, and window navigation was written twice. Qt fell behind: it opened
on an empty page, showed internal identifiers and lacked household management,
settings, backups and the guide. Rules such as route availability and refresh
order lived in GTK code, so every change had to be repeated.

## Decision

`presentation` owns what both desktops show. `gtk_ui` and `qt_ui` own how their
toolkit renders it.

### Shared screens

- `presentation` owns the definitions of the household, catalogue, settings,
  guide and recovery screens: structure, order, texts, dynamic fields, validation
  routing, confirmations and calls to workflows.
- The definitions use one toolkit-neutral view contract, also in `presentation`.
  Each toolkit implements it once. It holds only the elements these screens use
  and exposes no GTK or Qt type.
- Dashboard, history, details, reports, period and billing forms keep the typed
  screen models of `application/desktop/contract.py` and one native renderer for
  each toolkit. Behaviour beyond rendering has a shared owner in `presentation`.
- Definitions receive settings, backup, Drive and log capabilities as interfaces
  from `composition`.
- A definition moves out of `gtk_ui` when Qt receives it, and the GTK copy is
  removed in the same change.

### Navigation

- `presentation.navigation.ShellNavigation` owns the route list with captions and
  order, route availability, household management mode, guide targets,
  retained-context checks, the refresh order after a change, the details origin
  and the log banner state.
- Each main window inherits it and supplies hooks that render the given state.
  A hook does not decide a transition.
- The page shown and the current route are one state from the first window on.
  A page that fails to load stays current and its error is reported.
- Until a shared screen replaces it, an existing Qt page keeps its sidebar entry.
  A route Qt cannot show is absent from its sidebar.

### Look

- `presentation.palette` owns one light and one dark palette. Both toolkits derive
  their styles from it.
- Qt screens match GTK except for individual native elements: window frame, system
  file and message dialogs, scroll bars, the open list of a drop-down, text
  rendering and focus ring.

## Consequences

- A sidebar page, command or household field is added in one place.
- Widgets, clipboard, file choosers, timers and physical file writes remain in the
  UI adapters, as in ADR-0001.
- The type checker compares both implementations with the shared contract.
- Household, catalogue, guide, settings and startup recovery screens are shared. An import
  contract keeps their rules out of `gtk_ui` and `qt_ui`.
