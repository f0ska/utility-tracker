# Form design

Forms share a toolkit-neutral UX contract. Native GTK and Qt implementations keep
control ownership, navigation and workflow submission in their existing adapters.
This document does not select a Qt widget library or require a QML migration.

- Give every full form one visible purpose and persistent field labels, including units.
  Place explanatory text beside its section or field. Never use placeholders as the
  only label. Explain locked values and preserve accessible control names.
- Group related fields into ordered semantic sections. Center full-page content at a
  maximum of 760 px with a tightening threshold of 560 px, 24 px outer margins and
  24 px section spacing. Modal forms use 20 px outer margins and the same rhythm.
- A field row owns its caption, control and optional hint, with 8 px internal gaps
  and 16 px between rows. A section stack adds no second gap at that boundary.
- Existing cards contain substantive sections, records or summaries: 24 px padding,
  24 px between cards, a 1 px subtle border and 20 px corners on the theme base
  surface, with a shared subtle shadow. These paint and geometry tokens stay the
  same at every width and in existing modal cards, in light/dark and backdrop.
  Page headings, descriptions, alerts, empty-page messages and standalone
  toolbars/footer actions stay in the open page flow. Modal containment is unchanged.
  Details tables and associated tab content retain standalone table presentation;
  their grids use a 1 px border, 12 px corners and 8 px padding, without a card.
  Table cells fill adjacent rectangles without row/column gaps: a flat pale-blue
  header band and continuous row rules share 10 px vertical and 14 px horizontal
  cell padding. Text aligns left and numeric values right; long text wraps.
- Dashboard cards use two equal columns when two measured card minimum widths plus
  the 24 px gap fit; otherwise they form one full-width column. The last odd card
  remains centered at the common column width in the two-column layout.
- Page and form headings use blue left-aligned text with optional commands at the
  right of the same row, vertically centered. Details Back is a right-side command.
  An absent, empty or fully hidden command area reserves no widget width or gap.
  Empty form titles reserve no visible heading. When space is tight,
  the title and commands share bounded widths and wrap complete labels; command
  gaps remain 6 px and the title-to-command gap is 16 px. Content/footer actions
  keep their horizontal-fit or vertical arrangement.
- Preserve raw input on failed submission. Show wrapped, focusable feedback and
  reveal it on every failure, including repeated identical errors. Return focus to
  the relevant editable field when the workflow supplies a field key. Alerts expose
  their complete message to accessibility and accept keyboard focus on a non-editable
  container; their text is nonselectable and has no caret.
- Put actions after their fields, aligned to the end, with 16 px top spacing and
  6 px gaps. Arrange actions horizontally when their natural widths fit; stack them at constrained widths. Put cancellation before submission in
  reading and keyboard order. Give the primary action native suggested styling;
  destructive commands use native destructive styling. Provide explicit dismissal.
- Allow vertical scrolling. Details tab changes preserve the current valid scroll
  position; notebook focus must not automatically reveal the entire tall notebook.
  Other controls retain native focus reveal and notebook keyboard navigation.
  Avoid fixed field minimum widths and horizontal scrolling.
  Choices retain stable opaque keys, duplicate captions, optional blank identities and
  visible empty-state explanations. Dynamic fields use the same standard as static fields.
- Presentation helpers never parse values, construct commands, save data or navigate.
  Existing adapters retain validation, confirmation, stale-state and lifecycle ownership.

## Native GTK implementation

`ui.form_style.FormPage` composes `Adw.Clamp`, `Adw.PreferencesGroup` and
ordinary `Gtk.Entry` controls with separate persistent labels inside the existing
GTK shell. `entry_row` returns the actual entry; callers use its raw `get_text`/`set_text` contract and retain field keys.
`choice_row` hosts the existing native dropdown without changing its model or keys.
`add_actions` supplies a responsive action area. Already-scrollable embeddings reuse
its content/clamp instead of adding another scroller.

```python
page = FormPage("Налаштування")
fields = page.add_section("Рахунок")
number = entry_row(fields, "Особовий рахунок")
footer = page.add_actions()
action(footer, "Скасувати", close)
action(footer, "Зберегти", lambda: submit(number.get_text()), "btn-primary")
```

GTK requires libadwaita >= 1.2 and the `gir1.2-adw-1` system package. GTK owns native entry editing and selection; libadwaita owns section and clamp
composition. Application CSS owns semantic action colors, geometry and feedback
presentation across pages and dialogs.

Application action buttons share role-specific colors and the same 20 px rounding,
20 px content height, 8 by 16 px padding and 1 px border across pages and dialogs.
Blue identifies primary actions; red, amber and green identify danger, warning
and success. Application semantic colors remain recognizable in light and dark
schemes and inactive windows. Ordinary entries, dropdown buttons, workspace selectors
and secondary actions share neutral surface/text/border colors and a 38 px minimum
outer height (20 px content, 8 px vertical padding, 1 px border). Light controls use
#e5e5e5 surfaces and #2e2e2e text; dark controls use #454545 and #f5f5f5.
Hover, active and disabled states retain a shared palette. Button keyboard focus
uses a visible in-bounds surface tint without an outline or outer shadow; keyboard
focusability and activation remain available. Entry editing focus retains its blue
outline. Entries retain their rectangular shape and native editing;
workspace selectors retain their pill shape. Wrapped actions may grow. Compact copy,
sidebar, icon and banner controls retain their distinct functional geometry.

GTK `heading_row` owns the shared 18 px bold blue title role and optional inline
commands; descriptions remain below it. `content_card` owns existing card surfaces.
`FormSection` native descendants do not add a second painted surface; modal open
sections retain their existing containment. Details limits its synchronous
scroll-to-focus guard to exact notebook focus on the current viewport.
