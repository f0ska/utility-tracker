"""Connected services of the household, one service with its accounts, and the account directory."""
from collections.abc import Callable
from datetime import date, timedelta

from application.catalogue_storage import ProviderAvailabilityNotice
from application.desktop.household_workflow import kyiv_clock
from application.desktop.interfaces import DesktopWorkflows
from core.households import (
    HouseholdContext,
    HouseholdService,
    PendingFinalReading,
    ServiceAssignment,
)
from core.service_presets import BUILT_IN_PRESETS
from presentation.household_display import distinct_labels
from presentation.views import Card, Editor, Page

from .account_directory import ACCOUNT_DIRECTORY_TITLE, AccountDirectory
from .account_labels import account_labels, balance_label, supplier_account_labels
from .selection import has_selected_household
from .service_changes import ServiceChanges
from .service_connection import ServiceConnectionForm
from .terminal import terminal_editor

SERVICES_TITLE = 'Послуги оселі'
BACK_CAPTION = '← Назад'
OPEN_CAPTION = 'Детально'
OPEN_ACCOUNT_CAPTION = 'Деталі рахунку'

# Opens an account of the household; the text names the page it was opened from.
OpenAccount = Callable[[HouseholdContext, str, str], None]


def _is_built_in(service: HouseholdService) -> bool:
    presets = {(preset.key, preset.version) for preset in BUILT_IN_PRESETS.all()}
    return service.catalog_service_id is None and (service.preset_key, service.preset_version) in presets


class _Overview:
    """Services and accounts as the current month shows them."""

    def __init__(self, workflows: DesktopWorkflows, today: date):
        self.today = today
        self.month = today.strftime('%Y-%m')
        self.services = workflows.list_services()
        self.visible = [service for service in self.services
                        if (service.starts_on is None or service.starts_on <= today)
                        and (service.ends_on is None or today < service.ends_on)]
        self.names = distinct_labels([(service.service_id, service.title) for service in self.visible])
        self.histories = {service.service_id: workflows.service_histories(service.service_id)[0]
                          for service in self.services}
        self.current = {
            identity: max((row for row in rows if row.effective_month <= self.month),
                          key=lambda row: row.effective_month, default=None)
            for identity, rows in self.histories.items()
        }
        accounts = workflows.list_accounts()
        self.accounts = account_labels(workflows, accounts)
        self.balances = {account_id: balance_label(workflows.account_settlement(account_id))
                         for account_id in self.accounts}
        self._providers = distinct_labels([(p.supplier_id, p.name) for p in workflows.list_suppliers()])
        links = {link.supplier_account_id: link.supplier_id for link in workflows.list_supplier_accounts()}
        self._account_providers = {account.account_id: links.get(account.supplier_account_id or '')
                                   for account in accounts}

    def provider(self, assignment: ServiceAssignment) -> str:
        identity = assignment.provider_id or self._account_providers[assignment.account_id]
        return self._providers.get(identity or '', 'Без постачальника')

    def summary(self, service: HouseholdService) -> str:
        assignment = self.current[service.service_id]
        if assignment is None:
            return 'На поточний місяць послугу не налаштовано'
        account_id = assignment.account_id
        status = self.balances[account_id]
        if sum(row is not None and row.account_id == account_id for row in self.current.values()) > 1:
            status += ' · Спільний рахунок'
        return f'{self.provider(assignment)} · {status}'


class HouseholdServicesScreen:
    def __init__(
        self, workflows: DesktopWorkflows, view: Page, on_success: Callable[[], None], *, open_account: OpenAccount,
    ):
        self.workflows = workflows
        self.view = view
        self.on_success = on_success
        self.open_account = open_account
        self.service_id: str | None = None
        self.show_accounts = False
        self._changes = ServiceChanges(workflows, self._editor)
        self._directory = AccountDirectory(workflows, view, self._editor)

    def show_list(self) -> None:
        self.forget()
        self.refresh()

    def forget(self) -> None:
        """Return to the list at the next refresh."""
        self.service_id = None
        self.show_accounts = False

    def show_directory(self, context: HouseholdContext) -> None:
        self.workflows.validate_context(context)
        self.show_accounts = True
        self.refresh()

    def show_service(self, context: HouseholdContext, service_id: str) -> None:
        self.workflows.validate_context(context)
        self.service_id = service_id
        self.refresh()

    def changed(self) -> None:
        self.refresh()
        self.on_success()

    def _editor(self, title: str, *, dismiss: str | None = None, over: Editor | None = None) -> Editor:
        return self.view.new_editor(title, self.changed, dismiss=dismiss, over=over)

    def refresh(self) -> None:
        context = self.workflows.context
        if context is None or not has_selected_household(self.workflows):
            self.view.start(SERVICES_TITLE)
            self.view.add_text('Оберіть оселю')
            return
        overview = _Overview(self.workflows, kyiv_clock().date())
        if self.show_accounts:
            self._show_directory(context, overview)
            return
        service = next((item for item in overview.services if item.service_id == self.service_id), None)
        if service is None:
            self._show_services(context, overview)
        else:
            self._show_service(context, overview, service)

    # Account directory

    def _show_directory(self, context: HouseholdContext, overview: _Overview) -> None:
        self.view.start(ACCOUNT_DIRECTORY_TITLE, parent_title=SERVICES_TITLE)
        self.view.add_command('back', BACK_CAPTION, self.show_list)
        parent_title = f'{SERVICES_TITLE} > {ACCOUNT_DIRECTORY_TITLE}'
        self._directory.show(
            context, overview.accounts, overview.balances,
            lambda account_id: self.open_account(context, account_id, parent_title),
        )

    # Connected services

    def _show_services(self, context: HouseholdContext, overview: _Overview) -> None:
        view = self.view
        view.start(SERVICES_TITLE)
        view.add_command('new', 'Додати послугу', lambda: self._connect(context), role='primary')
        view.add_command('accounts', 'Усі рахунки', lambda: self.show_directory(context))
        if not overview.visible:
            view.add_text('Підключень ще немає')
        # Final readings of ended services stay reachable below the last card.
        commands: Page | Card = view
        for service in overview.visible:
            title = overview.names[service.service_id]
            commands = card = view.add_card(title, compact=True)
            card.add_text(overview.summary(service))
            card.add_command(
                (service.service_id, 'open'), OPEN_CAPTION,
                lambda identity=service.service_id: self.show_service(context, identity),
                label=f'{OPEN_CAPTION} · {title}',
            )
        for service in overview.services:
            if service.ends_on is not None and service.ends_on <= overview.today:
                self._add_pending_finals(commands, context, service)

    def _connect(self, context: HouseholdContext) -> Editor:
        self.workflows.validate_context(context)
        return self._connection_form(context)

    def _connection_form(
        self, context: HouseholdContext, service: HouseholdService | None = None, month: str | None = None,
    ) -> Editor:
        def succeeded(service_id: str) -> None:
            self.service_id = service_id

        return ServiceConnectionForm(
            self.workflows, self.view, self._editor, context, service, month, on_transfer=succeeded,
        ).editor

    # One service

    def _show_service(self, context: HouseholdContext, overview: _Overview, service: HouseholdService) -> None:
        view = self.view
        identity = service.service_id
        title = overview.names.get(identity, service.title)
        view.start(title, parent_title=SERVICES_TITLE)
        view.add_command('back', BACK_CAPTION, self.show_list)
        assignment = overview.current[identity]
        if assignment is None:
            view.add_text('На поточний місяць послугу не налаштовано')
        self._add_account_cards(context, overview, service, title)

        card = view.add_card('Налаштування послуги')
        if assignment is not None:
            if assignment.submission_supplier_account_id:
                submissions = supplier_account_labels(self.workflows)
                card.add_text('Подання показників · ' + submissions.get(
                    assignment.submission_supplier_account_id, 'Рахунок недоступний'))
            card.add_text(overview.provider(assignment))
            if assignment.billing_method == 'monthly_amount':
                card.add_text('Щомісячна сума від постачальника')
            else:
                plans = distinct_labels([(plan.plan_id, plan.name) for plan in self.workflows.list_plans()])
                card.add_text(f'Тариф: {plans.get(assignment.plan_id or "", "не задано")}')
        assignments = overview.histories[identity]
        if assignments:
            month = overview.month if assignment else min(row.effective_month for row in assignments)
            card.add_command('replace-account', 'Змінити платіжний рахунок',
                             lambda: self._directory.replacement(context, service, month, overview.accounts))
        self._add_menu(card, context, overview, service)
        if service.starts_on is not None:
            card.add_text(f'Постачання з {service.starts_on:%Y-%m-%d}')
        if service.ends_on is not None:
            card.add_text(f'Постачання до {service.ends_on - timedelta(days=1):%Y-%m-%d} включно')
        self._add_pending_finals(card, context, service)

    def _add_account_cards(
        self, context: HouseholdContext, overview: _Overview, service: HouseholdService, service_title: str,
    ) -> None:
        def add(title: str, account_id: str) -> Card:
            card = self.view.add_card(title)
            card.add_text(overview.accounts[account_id])
            card.add_text(overview.balances[account_id])
            card.add_command(
                ('account', title, account_id), OPEN_ACCOUNT_CAPTION,
                lambda: self.open_account(context, account_id, f'{SERVICES_TITLE} > {service_title}'),
            )
            return card

        assignment = overview.current[service.service_id]
        current = self.view if assignment is None else add('Поточний платіжний рахунок', assignment.account_id)
        _, activity = self.workflows.service_histories(service.service_id)
        latest = max((row for row in activity if row.effective_month <= overview.month),
                     key=lambda row: row.effective_month, default=None)
        if latest is None or not latest.active:
            current.add_text('Послуга неактивна в поточному місяці')
        previous = set(self.workflows.displaced_account_ids(context, service.service_id))
        for row in overview.histories[service.service_id]:
            if row.effective_month > overview.month:
                add(f'Запланований рахунок з {row.effective_month}', row.account_id)
            else:
                previous.add(row.account_id)
        previous.update(charge.account_id for period in self.workflows.history().periods
                        for charge in period.charges if charge.service_id == service.service_id)
        if assignment is not None:
            previous.discard(assignment.account_id)
        for account_id in overview.accounts:
            if account_id in previous:
                add('Попередній платіжний рахунок', account_id)

    def _add_menu(
        self, card: Card, context: HouseholdContext, overview: _Overview, service: HouseholdService,
    ) -> None:
        identity = service.service_id
        assignment = overview.current[identity]
        metered = assignment is not None and assignment.billing_method == 'metered'
        catalogued = service.catalog_service_id is not None
        built_in = _is_built_in(service)

        def add(action: str, caption: str, callback: Callable[[], Editor], *, destructive: bool = False) -> None:
            card.add_menu_command((identity, action), caption, callback, destructive=destructive)

        def retained(form: Callable[[HouseholdContext, str], Editor]) -> Callable[[], Editor]:
            def open_form() -> Editor:
                self.workflows.validate_context(context)
                return form(context, identity)

            return open_form

        if catalogued or built_in:
            add('binding', 'Прив’язати лічильники',
                lambda: self._changes.meter_bindings(context, service, overview.month))
        if catalogued and (service.ends_on is None or overview.today < service.ends_on):
            add('switch', 'Змінити постачальника', lambda: self._connection_form(context, service))
            add('cease', 'Припинити споживання ресурсу' if metered else 'Припинити послугу',
                lambda: self._changes.cessation(context, service), destructive=True)
        if not catalogued and metered:
            add('cease', 'Припинити споживання ресурсу', lambda: self._changes.cessation(context, service),
                destructive=True)
        if built_in:
            add('assignment', 'Рахунок і план з місяця', retained(self._changes.assignment))
        if not catalogued and not metered:
            add('disable', 'Останній активний місяць', retained(self._changes.disconnection))
        add('resume', 'Відновити з місяця', retained(self._changes.resumption))
        add('history', 'Історія призначень', retained(self._changes.history))

    def _add_pending_finals(self, target: Page | Card, context: HouseholdContext, service: HouseholdService) -> None:
        def pending_finals() -> set[PendingFinalReading]:
            return {pending for item in self.workflows.meter_installations(context) for pending in item.pending_finals
                    if pending.service_id == service.service_id and pending.actionable}

        def open_final(pending: PendingFinalReading) -> Editor:
            def validate() -> None:
                if pending not in pending_finals():
                    raise ValueError('Стан обліку змінився. Відкрийте розділ знову.')

            validate()
            return terminal_editor(
                self.workflows, lambda title: self._editor(title, dismiss='Скасувати'), context, service.service_id,
                pending=pending, revalidate=validate,
            )

        unique: dict[tuple[str, bool], PendingFinalReading] = {}
        for pending in sorted(pending_finals(), key=lambda row: (row.stream_id, row.episode_id)):
            unique.setdefault((pending.month, pending.resource_stop), pending)
        for key, pending in sorted(unique.items()):
            caption = f'Кінцеві показники за {pending.month}'
            if service.ends_on is not None and pending.closure_date == service.ends_on:
                caption = f'{service.title} · Передати показники за {pending.closure_date:%Y-%m-%d}'
            target.add_command((service.service_id, 'final-readings', key), caption,
                               lambda chosen=pending: open_final(chosen))

    # Notices of the dashboard

    def provider_followup(
        self, context: HouseholdContext, notice: ProviderAvailabilityNotice, *, switch: bool,
    ) -> Editor:
        """Return the form that answers a provider's end of supply, if the notice still holds."""
        self.workflows.validate_context(context)
        if context.household_id != notice.household_id:
            raise ValueError('Робочий простір змінився. Відкрийте дію знову.')
        service = next((row for row in self.workflows.list_services()
                        if row.service_id == notice.service_id and row.revision == notice.service_revision), None)
        current = next((item for item in self.workflows.provider_availability_notices(notice.household_id)
                        if item.service_id == notice.service_id and item.provider_id == notice.provider_id), None)

        def offered(item: ProviderAvailabilityNotice) -> str | None:
            return item.switch_month if switch else item.cessation_month

        month = offered(notice)
        if (service is None or month is None or current is None or current.cutoff_month != notice.cutoff_month
                or offered(current) != month):
            raise ValueError('Послуга або її доступність змінилася. Оновіть огляд оселі.')
        if switch:
            return self._connection_form(context, service, month)
        return self._changes.cessation(context, service, month)
