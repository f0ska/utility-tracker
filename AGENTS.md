# Utility Tracker project conventions

## Architecture

- Keep domain rules in `core`.
- Implement desktop workflows in `application/desktop` through the typed interface in [ADR-0001](docs/adr/0001-desktop-workflow-seam.md).
- Implement persistence in `adapters`.
- Wire concrete dependencies in `composition`.
- Keep the shared catalogue in `core/service_catalogue.py`.
- Keep household assignments under [household configuration](docs/service-model.md#ownership-and-compatibility).
- Preserve the dependency boundaries in [pyproject.toml](pyproject.toml).

## Desktop changes

- Keep GTK and Qt behavior consistent with the [shared screen contract](docs/adr/0004-shared-screens-and-navigation.md).
- Use Ukrainian for user-facing text in both desktops.
- Follow the [form design](docs/form-design.md) for shared forms.
- Keep toolkit-specific rendering in `gtk_ui` and `qt_ui`.
- Apply the [household accounting rules](docs/household-integration-spec.md) to changes involving readings, charges or payments.
- Follow the [meter rules](docs/meter-replacement-spec.md) for installation, replacement and removal.

## Verification

- Use the [development environment](docs/development.md#set-up-the-environment) for the [required checks](docs/development.md#checks), including both native conformance suites.
- Update affected [household coverage tables](docs/verification/household-coverage.md) alongside the implementation they track.
- For packaged builds, follow the [distribution checklist](docs/qt-distribution.md).
