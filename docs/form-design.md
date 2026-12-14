# Form design

Forms share a toolkit-neutral UX contract. Native GTK and Qt implementations keep
control ownership, navigation and workflow submission in their existing adapters.
This document does not select a Qt widget library or require a QML migration.

- Give every full form one visible purpose and persistent field labels, including units.
  Place explanatory text beside its section or field. Never use placeholders as the
  only label. Explain locked values and preserve accessible control names.
- Group related fields into ordered semantic sections. Full-page content fills the
  available width with 24 px outer margins and 24 px section spacing. Modal forms
  use 20 px outer margins and the same rhythm. Their content is centered at a
  maximum of 760 px with a tightening threshold of 560 px.
- A field row owns its caption, control and optional hint, with 8 px internal gaps
  and 16 px between rows. A section stack adds no second gap at that boundary.
- Existing cards contain substantive sections, records or summaries and retain
  24 px spacing between cards. Page headings, descriptions, alerts, empty-page
  messages and standalone toolbars/footer actions stay in the open page flow.
  Details tables and associated tab content retain standalone table presentation.
  Table cells fill adjacent rectangles without row or column gaps. Text aligns
  left and numeric values right. Long text wraps.
- Dashboard cards use two equal columns when two measured card minimum widths plus
  the 24 px gap fit; otherwise they form one full-width column. The last odd card
  remains centered at the common column width in the two-column layout.
- Page and form headings use left-aligned text with optional commands at the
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

`gtk_ui.form_style.FormPage` uses `Adw.PreferencesGroup` and ordinary `Gtk.Entry`
controls with separate persistent labels inside the existing GTK shell. Modal
pages use `Adw.Clamp`. `entry_row` returns the actual entry so callers can use its
raw `get_text`/`set_text` contract and retain field keys.
`choice_row` hosts the existing native dropdown without changing its model or keys.
`add_actions` supplies a responsive footer action area. Pass `heading_actions`
to place page commands alongside the title.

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

GTK takes its light and dark palette from the v8 design system. Standard
actions use 8 px corners with 9 px vertical and 14 px horizontal padding.
Primary actions use a solid fill. Secondary, success, warning and danger actions
use their soft fills. Hover, pressed and disabled treatments share the semantic
palette. Keyboard focus stays visible within action bounds. Wrapped actions may
grow. Compact copy, sidebar, icon and banner controls retain their distinct
functional geometry.

Ordinary entries, dropdowns and component count spinners share input paint and
focus styling, with 6 px corners and 9 px vertical and 12 px horizontal padding
for standard controls. The workspace selector and compact controls retain their
distinct geometry. Native check and radio selections use the primary accent.
The tariff editors share `component_count_spinner` and own the associated field
labels and component updates. Wrapped form feedback uses the danger alert role.

GTK `heading_row` owns the shared 19 px page title and optional inline commands.
Card and section headings use 18 px. Descriptions remain below the page title.
`content_card` uses a raised surface, a 1 px
border, 12 px corners and 20 px padding across light, dark and inactive windows.
Native section descendants share the card surface. Modal open sections retain
their existing containment. Details uses a neutral raised header and cell
padding of 11 px vertically and 10 px horizontally. Its synchronous
scroll-to-focus guard applies to exact notebook focus on the current viewport.

## Qt visual guidance

Cards use 24 px padding, a 1 px subtle border, 20 px corners and a subtle shadow
on the theme base surface, including modal cards and inactive windows. Page and
form headings use blue text. Details grids use a 1 px border, 12 px corners and
8 px padding, with a pale-blue header band, continuous row rules and cell
padding of 10 px vertically and 14 px horizontally.
