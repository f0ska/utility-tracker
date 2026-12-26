# Form design

Forms share a toolkit-neutral UX contract. `presentation` owns navigation, texts
and the definitions of shared screens; `gtk_ui` and `qt_ui` own native controls and
render the shared state. [ADR-0004](adr/0004-shared-screens-and-navigation.md)
records this split. A screen that is not shared yet keeps its definition and workflow
submission in its toolkit adapter.

The rules below apply to both desktops. The v8 design system
(`assets/utilitytracker-design-system-v8.html`) is the source of their look. Where the
GTK app and the catalogue differ, Qt follows the GTK app.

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
  the relevant editable field when the workflow supplies a field key. This feedback
  exposes its complete message to accessibility and accepts keyboard focus on a
  non-editable container; its text is nonselectable and has no caret. An
  acknowledgement window has one command, «OK», which takes the initial focus; its
  message takes none.
- Put actions after their fields, aligned to the end, with 16 px top spacing and
  6 px gaps. Arrange actions horizontally when their natural widths fit; stack them at constrained widths. Put cancellation before submission in
  reading and keyboard order. Give the primary action native suggested styling;
  destructive commands use native destructive styling. Provide explicit dismissal.
- Allow vertical scrolling. Details tab changes preserve the current valid scroll
  position; notebook focus must not automatically reveal the entire tall notebook.
  Other controls retain native focus reveal and notebook keyboard navigation.
  Avoid fixed field minimum widths and horizontal scrolling.
  Choices retain stable opaque keys, duplicate captions, optional blank identities and
  visible empty-state explanations. In a tight space GTK cuts the middle of a long
  selected caption, such as a file path; its open list shows the complete one.
  Dynamic fields use the same standard as static fields.
- Native composition helpers (`gtk_ui.form_style`, `qt_ui.form_style`) never parse
  values, construct commands, save data or navigate. Workflows own validation and
  stale-state checks; the screen definition owns confirmations and error placement.

## Shared screens

`presentation.views` holds the elements a shared screen is built from. `gtk_ui.views` and
`qt_ui.views` implement each one once, and the type checker compares both with it. A
definition never sees a toolkit type.

| Element | What a screen does with it |
| --- | --- |
| `Page` | Starts with a heading, its parent and its commands, then adds texts, headings, cards, filtered cards, tables, a listing, tabs, progress, steps or a command of its own. Creates form windows, also over another form. |
| `PageTabs` | Pages behind tabs across the whole window, each with its own heading and scrolling. |
| `Card` | Adds texts, tables, commands at its end and rarer commands behind «⋮», with separators between groups. A long menu has a fixed width and scrolls. |
| `FilteredCards` | A card of filters that fold away, with their count and a reset, and the matching cards below it. |
| `Table` | Rows of texts and `Badges` whose last column holds a «⋮» or commands of each row. |
| `Listing` | A heading, filters that fold away, and a table or a text below them. |
| `CardArea` | Content of one tab: texts and cards. |
| `PageForm` | A page made of form sections, records under headings, commands and feedback, for screens that change in place. Asks for confirmation, for a file, and to open an address in the browser. |
| `Form` | What a form window and a form page share: sections and fields under stable keys. |
| `Editor` | A form window: fields under stable keys, footer commands, feedback and dismissal. `check` has its caption above, `option` beside the box. |
| `FormArea` | Order of texts, headings, notices, commands, tables and nested sections with the rhythm of fields, groups or options; it can be hidden. `clear` makes room for changed fields; `Editor.take` keeps their raw text before that. |
| `Text` | A text, status or notice that changes; without a text it takes no space. |
| `Feedback` | The last failure of a part of a page, revealed and focused when it appears. |
| `CommandGroup` | Commands beside each other that come and go or are switched off together. |
| `Command` | A command of a form that changes its caption, visibility or availability, or is removed. |
| `SelectorView` | The household selector of the sidebar, or one command in its place. |

`FormArea.set_enabled` switches a section off while its operation runs. A file chooser is the
system dialog and offers only local files.

A form without fields is a confirmation: its first command dismisses it and has the focus.
A command of a page or card returns the form to open. A failure listed in
`presentation.command_errors` shows its text in the form, or on the page when no form is
open.

To add a shared screen:

1. Write the definition in `presentation`. Give it the workflows, its `Page` and the
   callbacks that leave it, and build the content in `refresh`.
2. Create it in `ShellNavigation` with a page of the current window and refresh it in
   `refresh_page`.
3. In both shells add the page to the stack.
4. Add an element to `presentation.views` only when a screen needs one that is missing,
   and implement it in both `views` modules.
5. Test the screen in `tests/parity`: household screens in `household_screen_cases.py`, the
   catalogue and the guide in `catalogue_cases.py`, the settings in `settings_cases.py`. Both
   desktops run them.

`gtk_ui` and `qt_ui` do not import household, catalogue or backup modules of `application` and
`core`, except for types the screen models carry; Import Linter rejects others.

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

## Shared look

`presentation.palette` holds the light and dark palettes of the v8 design system for
both desktops. `gtk_ui.styles` and `qt_ui.styles` derive their styles from it. Standard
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

The heading row owns the 19 px page title and optional inline commands. Titles use the
normal ink colour. Card and section headings use 18 px. Descriptions remain below the page title.
`content_card` uses a raised surface, a 1 px
border, 12 px corners and 20 px padding across light, dark and inactive windows.
Native section descendants share the card surface. Modal open sections retain
their existing containment. Details uses a neutral raised header and cell
padding of 11 px vertically and 10 px horizontally. In GTK its synchronous
scroll-to-focus guard applies to exact notebook focus on the current viewport.

The sidebar is 224 px wide with 12 px padding. Its entries, their order and captions
come from `presentation.navigation.SIDEBAR_ROUTES`. An entry has 8 px corners and an
18 px icon. The window opens at 1200x800 and shrinks to 1024x700.

## Native Qt implementation

`qt_ui.appearance.QtAppearance` applies the Fusion style, the palette and the
application stylesheet of `qt_ui.styles`. It follows the saved light, dark or automatic
theme and changes it while the application runs. Widgets take their look from the
dynamic properties `role` and `tone`; a page sets no colour or font of its own.

| Element | Property or helper |
| --- | --- |
| Page heading with commands | `qt_ui.form_style.PageTitle`, `HeadingRow` |
| Page margins and section spacing | `qt_ui.form_style.page_layout` |
| Card and its heading | `qt_ui.form_style.content_card`, `card_header` |
| Confirmation, message, file chooser | `qt_ui.dialogs.confirm_action`, `show_acknowledgement`, `choose_file` |
| Form window and its content | `qt_ui.dialogs.ModalWindow`, `qt_ui.form_style.FormPage` |
| Form section and rows | `FormPage.add_section`, `entry_row`, `choice_row`, `field_row`, `focus_entry` |
| Footer commands | `FormPage.add_actions`, `qt_ui.form_style.action_area`, `action_button` |
| Commands behind «⋯» | `qt_ui.controls.OverflowMenu` |
| Scrolling page or form | `qt_ui.scrolling.ScrollArea` |
| Label that wraps | `qt_ui.controls.TextLabel` |
| Table and its cells | `qt_ui.form_style.table`, `table_cell`; `total` marks a total |
| Tabs inside a page, tabs across the window | `qt_ui.controls.Tabs`, `PageTabWidget` |
| Feedback of a form or page | `qt_ui.form_style.FormFeedback` |
| Whole number with buttons | `qt_ui.controls.NumberField` |
| Layout whose height follows its width | `qt_ui.layouts.MeasuredLayout` |
| Tab order of fields added later | `qt_ui.form_style.order_tab_stops` |
| Action | `role` `primary`, `primary-soft`, `success`, `warning` or `danger`; none is secondary |
| Badge | `role` `status-badge` with the status `tone` |
| Alert | `role` `alert` with `tone` `info`, `success` or `danger`; `role` `form-error` |
| Status of an operation | `role` `form-status` |
| Muted caption | `role` `value-label` |
| Choice, check box | `qt_ui.controls.KeyDropDown`, `CheckBox`; a choice is as wide as its selected caption |
| Keyboard focus of a button, choice, tab or drop-down | `qt_ui.focus_ring.FocusRing`; `set_focus_area` draws the ring around a row |
| Heading or command that folds content away | `qt_ui.controls.FoldButton`, `DisclosureButton` |
| Count of active filters, progress text | `role` `filter-count`, `progress` |
| Notice inside a form | `role` `prompt` |
| Message above the page heading | the log banner and the update strip of `qt_ui.shell` |
| Form content that narrows in a wide window | `qt_ui.layouts.ClampLayout` |

The update strip shows a newer version above the page heading, in information colours and below
the log banner when both are visible: its offer, download, restart or failure, each with its
commands. It wraps its text instead of cutting it and never takes the
focus: a click on its commands leaves the focus where it was, Tab reaches them. «Сховати» keeps
it away until the next start, while «Оновлення» in the settings keeps the state and the same commands.
Only Qt has the strip, because no GTK build is packaged; `presentation.navigation` holds its state.

From «Перезапустити» until a failure or the end of the program the whole content of the window is
switched off, so nothing changes after the database is copied. The window can still be closed. After a
failure the focus returns to its control; only a command given in the settings leads it to the
failure shown there.

`qt_ui.scrolling.PageStack` slides a new page in for 250 ms and the sidebar highlight
fades for 200 ms, as in GTK. `ScrollArea` draws its bar over the content and never
scrolls sideways. The list of a drop-down opens below its field, as wide as its longest
caption, and scrolls after ten rows.

A button, choice or tab shows its focus ring, and a drop-down its focus border, by the rules of
GTK. Text and number fields show their border for every focus.

- The last key or mouse press before a control took the focus decides: a key shows it, a mouse
  press does not. So a window opened by a click shows none until a key moves the focus. One
  opened by a key shows it on its first command; GTK does not.
- The same decides when a menu or list closes and the focus returns: Escape shows it, a mouse
  press does not.
- A key that only acts on the focused control, such as Space or an arrow on the tabs, changes
  nothing. A key together with Shift, Ctrl, Alt or Super shows it.
- A focus that returns with its window keeps the earlier state.

The ring follows the edge and corners of the control, white on a primary action.

Texts that Qt itself supplies, such as the context menu of a field and standard dialog buttons,
are Ukrainian in every system language. Numbers, dates and shortcuts keep their form.

A widget without a parent is never made visible: Qt would show it as a window of its own.
In a modal window Enter runs only the focused command and Escape
closes the window.

The layout margins of a card lie inside its 1 px border. Qt screens differ from GTK only
in the window frame, system file and message dialogs, scroll bars, the frame and marks of
the open list of a drop-down, the look of the context menu of a field, text rendering, the
focus ring in a window opened by a key and its duration: GTK removes a ring about three seconds
after the last key. Escape closes a Qt confirmation without an
answer; the GTK one is closed with its command.
