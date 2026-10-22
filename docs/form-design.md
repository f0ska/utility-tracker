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
- Preserve raw input on failed submission. Show wrapped, focusable feedback and
  reveal it on every failure, including repeated identical errors. Return focus to
  the relevant editable field when the workflow supplies a field key. Alerts expose
  their complete message to accessibility and accept keyboard focus on a non-editable
  container; their text is nonselectable and has no caret.
- Put actions after their fields, aligned to the end, with 16 px top spacing and
  6 px gaps. Arrange actions horizontally when their natural widths fit; stack them at constrained widths. Put cancellation before submission in
  reading and keyboard order. Give the primary action native suggested styling;
  destructive commands use native destructive styling. Provide explicit dismissal.
- Allow vertical scrolling. Avoid fixed field minimum widths and horizontal scrolling.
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
Hover, active and disabled states retain a shared palette, with a visible blue
keyboard focus outline. Entries retain their rectangular shape and native editing;
workspace selectors retain their pill shape. Wrapped actions may grow. Compact copy,
sidebar, icon and banner controls retain their distinct functional geometry.
