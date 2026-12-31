"""Routes, availability and page transitions of the main window of both desktops."""
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, ClassVar, Protocol

from application.catalogue_storage import ProviderAvailabilityNotice
from application.desktop.contract import (
    ActionKey,
    ConflictError,
    DashboardScreen,
    DesktopActionCommand,
    DesktopWorkflowError,
    DetailsScreen,
    RefreshTarget,
)
from application.desktop.household_workflow import kyiv_clock
from application.desktop.interfaces import DesktopWorkflows
from application.updates import RELEASE_PAGE, InstallStage
from constants import APP_LOGGER_NAME
from core.households import HouseholdContext, PendingFinalReading
from presentation.catalogue.screen import CatalogueScreen
from presentation.command_errors import command_error_message
from presentation.entry_forms import EntryFormFlows
from presentation.getting_started import GuideState, render_guide
from presentation.households.accounts import HouseholdAccountScreen
from presentation.households.management import (
    HouseholdManagementScreen,
    household_creation_editor,
)
from presentation.households.meters import HouseholdMetersScreen
from presentation.households.selection import (
    HouseholdSelector,
    has_selected_household,
)
from presentation.households.services import HouseholdServicesScreen
from presentation.households.terminal import terminal_editor
from presentation.settings.screen import SettingsScreen, SettingsServices
from presentation.settings.updates import UpdateService
from presentation.updates import (
    BROWSER_FAILURE_MESSAGE,
    UpdateCommand,
    update_commands,
    update_strip_message,
)
from presentation.views import Page, PageForm, PageTabs, SelectorView

LOGGER = logging.getLogger(APP_LOGGER_NAME)

DASHBOARD = "dashboard"
HISTORY = "history"
METERS = "meters"
SERVICES = "services"
CATALOGUE = "catalogue"
SETTINGS = "settings"
GETTING_STARTED = "getting-started"
MANAGEMENT = "household-management"
SERVICE_ACCOUNT = "service-account"
DETAILS = "details"

READINGS_CAPTION = "Показники"
OPEN_LOG_CAPTION = "Відкрити лог"
HIDE_BANNER_CAPTION = "Сховати"
LOG_BANNER_REFRESH_SECONDS = 3
SELECT_HOUSEHOLD = "Оберіть оселю, щоб продовжити"


@dataclass(frozen=True)
class SidebarRoute:
    route: str
    caption: str
    icon: str
    # Below the household selector, next to the readings command.
    footer: bool = False


SIDEBAR_ROUTES = (
    SidebarRoute(DASHBOARD, "Панель", "dashboard"),
    SidebarRoute(HISTORY, "Історія", "history"),
    SidebarRoute(METERS, "Лічильники", "meters"),
    SidebarRoute(SERVICES, "Послуги оселі", "services"),
    SidebarRoute(CATALOGUE, "Послуги й тарифи", "tariffs"),
    SidebarRoute(SETTINGS, "Налаштування", "settings"),
    SidebarRoute(GETTING_STARTED, "Початок роботи", "getting-started", footer=True),
)

# Routes that need neither a selected household nor the end of household management.
_WORKSPACE_FREE_ROUTES = frozenset({MANAGEMENT, GETTING_STARTED, CATALOGUE, SETTINGS})
_SIDEBAR_OWNERS = {SERVICE_ACCOUNT: SERVICES, DETAILS: HISTORY}


class ApplicationLog(Protocol):
    def get_log_status(self) -> Mapping[str, Any]: ...

    def get_log_path(self) -> str: ...

    def mark_logs_seen(self) -> None: ...


def log_banner_text(status: Mapping[str, Any]) -> str | None:
    """Describe warnings the user has not dismissed, or None when there are none."""
    unseen = status["unseen_count"]
    if unseen <= 0:
        return None
    kind = "помилки" if status["error_count"] else "попередження"
    return f"Є нові {kind} в журналі: {unseen}. Останній запис: {status['last_message']}"


class ShellNavigation:
    """Main window state and transitions. A desktop supplies the hooks below them."""

    workflows: DesktopWorkflows
    application_log: ClassVar[ApplicationLog]
    entry_forms: EntryFormFlows
    household_selector: HouseholdSelector
    household_management: HouseholdManagementScreen
    meters: HouseholdMetersScreen
    services: HouseholdServicesScreen
    accounts: HouseholdAccountScreen
    catalogue: CatalogueScreen
    guide_page: Page
    settings: SettingsScreen | None

    def _initialize_shell_navigation(self) -> None:
        self._managing_households = False
        self._has_active_households = False
        self.active_tab = DASHBOARD
        self.details_period: str | None = None
        self.details_origin = DASHBOARD
        self._updates: UpdateService | None = None
        self._update_strip_hidden = False

    def _entry_form_effects(self) -> dict[str, Any]:
        """What the entry forms of a desktop need from its window."""
        return {
            "workflows": lambda: self.workflows,
            "refresh": lambda targets: self._apply_refreshes(targets),
            "validate_context": lambda context: self._validate_retained_context(context),
            "show_error": lambda *args, **kwargs: self.show_error_dialog(*args, **kwargs),
        }

    def _create_screens(
        self, selector: SelectorView, *, management: Page, meters: Page, services: Page, account: Page,
        catalogue: PageTabs, guide: Page, catalogue_only: bool,
        settings: tuple[PageForm, SettingsServices] | None = None,
    ) -> None:
        """Create the shared screens on the pages of the current window.

        A catalogue_only database began empty and holds no plans of built-in service types.
        """
        self.household_selector = HouseholdSelector(
            self.workflows, selector, self._workspace_changed,
            open_management=lambda: self.switch_tab(MANAGEMENT),
            open_create=lambda: self._open_household_creation(),
        )
        self.household_management = HouseholdManagementScreen(
            self.workflows, management, self._refresh_household_selector,
            open_final_period=self._open_archive_final_period,
        )
        self.meters = HouseholdMetersScreen(
            self.workflows, meters, self._household_changed, open_final_period=self._open_meter_final_period,
        )
        self.services = HouseholdServicesScreen(
            self.workflows, services, self._household_changed, open_account=self.open_service_account,
        )
        self.accounts = HouseholdAccountScreen(
            self.workflows, account, self._household_changed, back=self.close_service_account,
        )
        self.catalogue = CatalogueScreen(
            self.workflows, catalogue, today=lambda: kyiv_clock().date(),
            on_changed=self._household_changed, on_cutoff_changed=self._provider_cutoff_changed,
            allow_older_provider_actions=not catalogue_only,
            shared_plans_allowed=lambda: not catalogue_only and self._workspace_actions_allowed(),
        )
        self.guide_page = guide
        self.settings = None if settings is None else SettingsScreen(
            settings[1], settings[0], is_shown=lambda: self.active_tab == SETTINGS,
            on_reporting_changed=self._household_changed,
        )
        self._updates = None if settings is None else settings[1].updates

    def _start_shell_navigation(self) -> None:
        self._show_route(DASHBOARD)
        self._refresh_household_selector()
        self.refresh_dashboard()
        self.refresh_log_banner()
        self.refresh_update_strip()
        if self._updates is not None:
            self._updates.attach(self)

    def stop_following_sessions(self) -> None:
        """Take no more reports about backups and updates when the window goes away."""
        if self.settings is not None:
            self.settings.close()
        if self._updates is not None:
            self._updates.detach(self)

    # Availability

    def _workspace_actions_allowed(self) -> bool:
        return not self._managing_households and has_selected_household(self.workflows)

    def route_enabled(self, route: str) -> bool:
        if route == DASHBOARD:
            return not self._managing_households or not self._has_active_households
        if route in _WORKSPACE_FREE_ROUTES:
            return True
        if route == SERVICES and not self._has_active_households:
            return False
        return self._workspace_actions_allowed()

    @property
    def readings_enabled(self) -> bool:
        return self._workspace_actions_allowed()

    @property
    def active_sidebar_route(self) -> str:
        return _SIDEBAR_OWNERS.get(self.active_tab, self.active_tab)

    # Page transitions

    def _show_route(self, route: str) -> None:
        self.active_tab = route
        self.show_page(route)
        self.apply_sidebar_state()

    def switch_tab(self, route: str, *, preserve_history: bool = False) -> None:
        if route == SERVICE_ACCOUNT or not self.route_enabled(route):
            return
        if route == MANAGEMENT and not self._managing_households:
            self.workflows.enter_household_management()
            self._managing_households = True
            self.services.forget()
            self.accounts.forget()
            self.details_period = None
        previous = self.active_tab
        self._show_route(route)
        if route in (DASHBOARD, GETTING_STARTED):
            self.refresh_dashboard()
        elif route == SETTINGS:
            # The settings follow the backups while they are shown.
            if self.settings is not None and previous != SETTINGS:
                self.settings.open()
        else:
            self.refresh_page(route, restart=not preserve_history)
        if self._managing_households or route == METERS:
            self._refresh_household_selector()

    def _refresh_household_selector(self) -> None:
        self._has_active_households = bool(self.workflows.list_households())
        self.apply_sidebar_state()
        self.household_selector.refresh(
            managing=self._managing_households,
            on_management_page=self.active_tab == MANAGEMENT,
        )

    def _workspace_changed(self) -> None:
        self._managing_households = False
        self.details_period = None
        self._refresh_household_selector()
        if self._workspace_actions_allowed():
            self.refresh_history()
            self.refresh_meters()
        self.refresh_page(SERVICES, restart=True)
        self.refresh_page(SERVICE_ACCOUNT, restart=True)
        self.switch_tab(DASHBOARD)

    def show_details_view(self, period: str, origin: str = DASHBOARD) -> None:
        if not self._workspace_actions_allowed():
            return
        try:
            screen = self.workflows.details(period)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", command_error_message(error))
            self.switch_tab(origin)
            return
        self.show_details(
            replace(screen, back_label="← Назад"),
            parent_title="Історія" if origin == HISTORY else "Панель",
        )
        self.details_period = screen.period
        self.details_origin = origin
        self._show_route(DETAILS)

    def close_details(self) -> None:
        self.switch_tab(self.details_origin, preserve_history=True)

    def open_dashboard_details(self, period: str) -> None:
        self.show_details_view(period, origin=DASHBOARD)

    def open_history_details(self, period: str) -> None:
        self.show_details_view(period, origin=HISTORY)

    # Refreshes

    def refresh_page(self, route: str, *, restart: bool = False) -> None:
        """Reload one page; restart returns it to its first view."""
        if route == SERVICES:
            if restart:
                self.services.forget()
            self.services.refresh()
        elif route == SERVICE_ACCOUNT:
            if restart:
                self.accounts.forget()
            self.accounts.refresh()
        elif route == METERS:
            self.meters.refresh()
        elif route == MANAGEMENT:
            self.household_management.refresh()
        elif route == CATALOGUE:
            self.catalogue.refresh()
        elif route == HISTORY:
            self.refresh_history_page(restart=restart)

    def refresh_dashboard(self) -> None:
        active = self._has_active_households
        allowed = active and self._workspace_actions_allowed()
        help_open = self.active_tab == GETTING_STARTED
        blocked = active and not allowed
        screen = self.workflows.dashboard() if allowed else None
        self.show_dashboard_prompt(f"{SELECT_HOUSEHOLD}." if blocked else None)
        if screen is not None and screen.has_saved_charge:
            self.show_dashboard(screen)
            if not help_open:
                return
        if not help_open and blocked:
            return
        progress = self.workflows.getting_started(screen) if screen is not None else None
        guide = GuideState(self.workflows.context, progress, active)
        if not active or (screen is not None and not screen.has_saved_charge):
            self._render_guide(self.show_dashboard_guide(screen), guide)
        if help_open:
            self._render_guide(self.guide_page, guide)

    def refresh_history(self) -> None:
        if self._workspace_actions_allowed():
            self.refresh_page(HISTORY)

    def refresh_meters(self) -> None:
        if self._workspace_actions_allowed():
            self.refresh_page(METERS)
        self._refresh_household_selector()

    def refresh_accounts(self) -> None:
        if self._workspace_actions_allowed():
            self.refresh_page(SERVICE_ACCOUNT)
            self.refresh_page(SERVICES)

    def refresh_tariffs(self) -> None:
        self.refresh_page(CATALOGUE)

    def _apply_refreshes(self, targets: Iterable[RefreshTarget]) -> None:
        """Apply workflow refresh effects once, in a stable order."""
        requested = frozenset(targets)
        for target, refresh in (
            (RefreshTarget.METERS, self.refresh_meters),
            (RefreshTarget.ACCOUNTS, self.refresh_accounts),
            (RefreshTarget.DASHBOARD, self.refresh_dashboard),
            (RefreshTarget.HISTORY, self.refresh_history),
            (RefreshTarget.TARIFFS, self.refresh_tariffs),
        ):
            if target in requested:
                refresh()
        if (
            RefreshTarget.DETAILS in requested
            and self.active_tab == DETAILS
            and self.details_period is not None
        ):
            self.show_details_view(self.details_period, self.details_origin)

    def _household_changed(self) -> None:
        self.refresh_dashboard()
        self.refresh_history()

    def _provider_cutoff_changed(self) -> None:
        if self._workspace_actions_allowed():
            self.refresh_page(SERVICES)
            self.refresh_meters()
        self._household_changed()

    # Household screens and forms

    def _open_archive_final_period(self, pending: PendingFinalReading) -> None:
        context = self.workflows.select_household(pending.household_id)
        self._workspace_changed()
        self._open_meter_final_period(
            context, pending, lambda: self.workflows.validate_archive_final_reading(context, pending),
        )

    def _open_meter_final_period(
        self, context: HouseholdContext, pending: PendingFinalReading, revalidate: Callable[[], object],
    ) -> None:
        # Only a pending reading that names its service offers this command.
        assert pending.service_id is not None
        terminal_editor(
            self.workflows, lambda title: self.meters.view.new_editor(title, self._provider_cutoff_changed),
            context, pending.service_id, pending=pending, revalidate=revalidate,
        ).present()

    def open_service_account(self, context: HouseholdContext, account_id: str, parent_title: str) -> None:
        if self._workspace_actions_allowed():
            self.accounts.show(context, account_id, parent_title=parent_title)
            self._show_route(SERVICE_ACCOUNT)

    def close_service_account(self) -> None:
        if self._workspace_actions_allowed() and self.accounts.context == self.workflows.context:
            self._show_route(SERVICES)
            self.refresh_page(SERVICES)

    def open_provider_followup(
        self, context: HouseholdContext | None, notice: ProviderAvailabilityNotice, *, switch: bool,
    ) -> None:
        if not self._validate_retained_context(context):
            return
        assert context is not None
        try:
            self.services.provider_followup(context, notice, switch=switch).present()
        except ValueError as error:
            self.show_error_dialog("Помилка", command_error_message(error))

    def _open_household_creation(self) -> None:
        if self._managing_households:
            self.switch_tab(MANAGEMENT)
        context = self.workflows.context
        assert context is not None

        def create(name: str, address: str | None) -> None:
            household = self.workflows.create_household(context, name, address)
            if not self._managing_households:
                self.workflows.select_household(household.household_id)

        def created() -> None:
            if self._managing_households:
                self.household_management.changed()
            else:
                self._workspace_changed()

        household_creation_editor(self.household_management.view, create, created).present()

    # Getting-started guide

    def _render_guide(self, page: Page, guide: GuideState) -> None:
        render_guide(page, guide, lambda target: self._navigate_guide(guide, target))

    def _navigate_guide(self, guide: GuideState, target: str) -> None:
        try:
            self.workflows.validate_context(guide.context)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", command_error_message(error))
            return
        if target == "household":
            if self.workflows.list_households():
                self.switch_tab(MANAGEMENT)
            else:
                self._open_household_creation()
            return
        if not self._workspace_actions_allowed():
            return
        categories = {
            "providers": "providers" if guide.progress is not None and guide.progress.providers else "services",
            "catalogue": "services",
            "tariffs": "tariffs",
        }
        if target in categories:
            self.switch_tab(CATALOGUE)
            self.catalogue.show_category(categories[target])
        elif target == "period":
            self.show_readings_entry_dialog()
        else:
            self.switch_tab(target)

    # Commands retained by rendered pages, bound to the workspace they were read from

    def _validate_retained_context(self, context: HouseholdContext | None) -> bool:
        try:
            if not self._workspace_actions_allowed():
                raise ConflictError(SELECT_HOUSEHOLD)
            self.workflows.validate_context(context)
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", command_error_message(error))
            return False
        return True

    def open_retained_dashboard_details(self, period: str, context: HouseholdContext | None) -> None:
        if self._validate_retained_context(context):
            self.open_dashboard_details(period)

    def open_retained_history_details(self, period: str, context: HouseholdContext | None) -> None:
        if self._validate_retained_context(context):
            self.open_history_details(period)

    def open_retained_quick_report(self, period: str, context: HouseholdContext | None) -> None:
        if self._validate_retained_context(context):
            self.open_quick_report(period)

    def open_retained_history_export(self, context: HouseholdContext | None) -> None:
        if self._validate_retained_context(context):
            self.open_history_export()

    def copy_retained_amount(self, amount: Decimal, context: HouseholdContext | None) -> bool:
        if not self._validate_retained_context(context):
            return False
        try:
            self.copy_amount(amount)
        except Exception:
            self.show_error_dialog("Помилка", "Не вдалося скопіювати суму")
            return False
        return True

    def copy_amount(self, amount: Decimal) -> None:
        self.copy_text(f"{amount:.2f}")

    def perform_retained_dashboard_action(self, command: DesktopActionCommand) -> None:
        try:
            if not self._workspace_actions_allowed():
                raise ConflictError(SELECT_HOUSEHOLD)
            if command.context != self.workflows.context:
                raise ConflictError("Робочий простір змінився; відкрийте форму знову")
            if command.action in (ActionKey.SKIP, ActionKey.CANCEL_SKIP):
                result = self.workflows.execute_action(command)
                self._apply_refreshes(result.refresh)
                return
        except DesktopWorkflowError as error:
            self.show_error_dialog("Помилка", command_error_message(error))
            return
        if command.action is ActionKey.BILLED:
            self.open_billed_form(command.period, command.service_key)
        elif command.action is ActionKey.PAY:
            self.open_payment_form(command.period, command.service_key)
        else:
            raise ValueError(f"Unsupported dashboard action: {command.action!r}")

    # Entry forms

    def show_readings_entry_dialog(self, period: str | None = None) -> None:
        if self._workspace_actions_allowed():
            self.entry_forms.open_readings(period)

    def open_quick_report(self, period: str) -> None:
        if self._workspace_actions_allowed():
            self.entry_forms.open_quick_report(period)

    def open_history_export(self) -> None:
        if self._workspace_actions_allowed():
            self.entry_forms.open_export()

    def open_billed_form(self, period: str, service_key: str) -> None:
        self.entry_forms.open_billed(period, service_key)

    def open_payment_form(self, period: str, service_key: str) -> None:
        self.entry_forms.open_payment(period, service_key)

    # Log banner

    def refresh_log_banner(self) -> bool:
        """Show current warnings; True keeps a periodic toolkit timer running."""
        self.show_log_banner(log_banner_text(self.application_log.get_log_status()))
        return True

    def open_log(self) -> None:
        path = self.application_log.get_log_path()
        try:
            self.open_file(path)
        except Exception:
            self.show_info_dialog("Журнал", f"Файл журналу:\n{path}")

    def hide_log_banner(self) -> None:
        self.application_log.mark_logs_seen()
        self.refresh_log_banner()

    # Update strip

    def update_state_changed(self) -> None:
        # Input returns first: a failure in the settings may then take the focus.
        self.block_input(self._updates is not None and self._updates.status.stage is InstallStage.COPYING)
        if self.settings is not None:
            self.settings.updates.sync()
        self.refresh_update_strip()

    def refresh_update_strip(self) -> None:
        status = None if self._updates is None or self._update_strip_hidden else self._updates.status
        message = "" if status is None else update_strip_message(status)
        self.show_update_strip(message or None, () if status is None else update_commands(status))

    def hide_update_strip(self) -> None:
        """Keep the strip away until the next start; the settings still show the state."""
        self._update_strip_hidden = True
        self.refresh_update_strip()

    def perform_update_command(self, command: UpdateCommand) -> None:
        assert self._updates is not None
        if command is UpdateCommand.RELEASE_PAGE:
            self.open_release_page()
        elif command is UpdateCommand.RESTART:
            self._updates.restart()
        else:
            self._updates.install()

    def open_release_page(self) -> None:
        # Only a window with settings has an offer.
        assert self.settings is not None
        if not self.settings.view.open_address(RELEASE_PAGE):
            self.show_info_dialog("Оновлення", BROWSER_FAILURE_MESSAGE)

    # Acknowledgements

    def show_info_dialog(self, title: str, message: str) -> None:
        self.show_acknowledgement(title, message, "info")

    def show_success_dialog(self, title: str, message: str) -> None:
        self.show_acknowledgement(title, message, "success")

    def show_error_dialog(self, title: str, message: str, transient_for: Any = None) -> None:
        LOGGER.error("%s: %s", title, message)
        self.refresh_log_banner()
        self.show_acknowledgement(title, f"❌ {message}", "danger", transient_for)

    # Hooks of one desktop: they render the given state and own no transition

    def show_page(self, route: str) -> None:
        raise NotImplementedError

    def apply_sidebar_state(self) -> None:
        """Mark active_sidebar_route and apply route_enabled and readings_enabled."""
        raise NotImplementedError

    def refresh_history_page(self, *, restart: bool) -> None:
        """Reload the history; restart returns it to its first view."""
        raise NotImplementedError

    def show_dashboard_prompt(self, message: str | None) -> None:
        """Replace the dashboard with a prompt, or show the dashboard for None."""
        raise NotImplementedError

    def show_dashboard(self, screen: DashboardScreen) -> None:
        raise NotImplementedError

    def show_dashboard_guide(self, screen: DashboardScreen | None) -> Page:
        """Show the reminders of the screen on the dashboard and return the page below them."""
        raise NotImplementedError

    def show_details(self, screen: DetailsScreen, *, parent_title: str) -> None:
        raise NotImplementedError

    def copy_text(self, text: str) -> None:
        raise NotImplementedError

    def show_log_banner(self, message: str | None) -> None:
        raise NotImplementedError

    def show_update_strip(self, message: str | None, commands: Iterable[UpdateCommand]) -> None:
        """Show the message with these commands, or nothing for None; never take the focus."""
        raise NotImplementedError

    def block_input(self, blocked: bool) -> None:
        """Take no input in the window except closing it; afterwards the focus is where it was."""
        raise NotImplementedError

    def open_file(self, path: str) -> None:
        raise NotImplementedError

    def show_acknowledgement(self, title: str, message: str, role: str, parent: Any = None) -> None:
        raise NotImplementedError
