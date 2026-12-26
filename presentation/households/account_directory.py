"""All payment accounts of the household, their setup and the replacement of a service account."""
from collections.abc import Callable, Mapping
from typing import Literal

from application.desktop.household_contract import AccountReplacementPreview
from application.desktop.interfaces import DesktopWorkflows
from application.household_storage import NewPaymentAccount
from core.households import HouseholdContext, HouseholdService
from presentation.household_display import distinct_labels
from presentation.views import Editor, Page

from .account_labels import supplier_account_labels
from .service_changes import require_service

ACCOUNT_DIRECTORY_TITLE = 'Рахунки оселі'


class AccountDirectory:
    def __init__(self, workflows: DesktopWorkflows, view: Page, open_editor: Callable[[str], Editor]):
        self.workflows = workflows
        self.view = view
        self._open_editor = open_editor

    def show(
        self, context: HouseholdContext, captions: Mapping[str, str], balances: Mapping[str, str],
        open_account: Callable[[str], None],
    ) -> None:
        view = self.view
        if captions:
            table = view.add_table(
                ('Рахунок', 'Баланс', 'Дії'),
                [(caption, balances[account_id]) for account_id, caption in captions.items()],
                expanding_columns=(0,),
            )
            for row, (account_id, caption) in enumerate(captions.items()):
                table.add_command(row, account_id, 'Деталі рахунку',
                                  lambda identity=account_id: open_account(identity),
                                  label=f'Деталі рахунку · {caption}')
        else:
            view.add_text('Рахунків ще немає')
        card = view.add_card('Керування рахунками')
        setups: tuple[tuple[Literal['supplier', 'supplier_account', 'account'], str], ...] = (
            ('supplier', 'Новий постачальник'), ('supplier_account', 'Новий особовий рахунок'),
            ('account', 'Новий фінансовий рахунок'),
        )
        for kind, caption in setups:
            card.add_command(kind, caption, lambda chosen=kind: self.setup(context, chosen))

    def setup(self, context: HouseholdContext, kind: Literal['supplier', 'supplier_account', 'account']) -> Editor:
        workflows = self.workflows
        workflows.validate_context(context)
        if kind == 'supplier':
            editor = self._open_editor('Постачальник')
            editor.entry('name', 'Назва')
            editor.action('Створити', lambda: workflows.create_supplier(context, editor.text('name')))
        elif kind == 'supplier_account':
            editor = self._open_editor('Особовий рахунок постачальника')
            providers = distinct_labels([(p.supplier_id, p.name) for p in workflows.list_suppliers()])
            editor.choice('supplier', 'Постачальник', providers.items())
            editor.entry('number', 'Номер')
            editor.action('Створити', lambda: workflows.create_supplier_account(
                context, editor.key('supplier'), editor.text('number')))
        else:
            editor = self._open_editor('Фінансовий рахунок')
            editor.entry('title', 'Назва')
            editor.choice('supplier_account', 'Особовий рахунок',
                          [('', 'Не задано'), *supplier_account_labels(workflows).items()], '')
            editor.action('Створити', lambda: workflows.create_account(
                context, editor.text('title'), editor.key('supplier_account') or None))
        return editor

    def replacement(
        self, context: HouseholdContext, service: HouseholdService, month: str, captions: Mapping[str, str],
    ) -> Editor:
        workflows = self.workflows
        require_service(workflows, context, service)
        accounts = {account.account_id: account for account in workflows.list_accounts()}
        providers = distinct_labels([(p.supplier_id, p.name) for p in workflows.list_suppliers()])
        editor = self._open_editor('Змінити платіжний рахунок')
        editor.entry('month', 'Місяць набуття чинності РРРР-ММ', month)
        editor.choice('target', 'Платіжний рахунок', [('', 'Створити новий'), *captions.items()], '')
        editor.entry('title', 'Назва нового рахунку')
        editor.choice('provider', 'Постачальник нового рахунку', [('', 'Без постачальника'), *providers.items()], '')
        editor.entry('number', 'Номер нового рахунку')
        summary = editor.body.add_text('')
        preview: AccountReplacementPreview | None = None

        def invalidate() -> None:
            nonlocal preview
            preview = None
            summary.set_visible(False)
            confirm.set_enabled(False)

        def prepare() -> None:
            nonlocal preview
            invalidate()
            key = editor.key('target')
            draft = accounts[key] if key else NewPaymentAccount(
                editor.text('title'), editor.key('provider') or None, editor.text('number') or None)
            result = workflows.preview_account_replacement(context, service, editor.text('month'), draft)
            caption = captions[key] if key else ' · '.join(filter(None, (
                editor.text('title'), providers.get(editor.key('provider'), 'Без постачальника'),
                editor.text('number'))))
            interval = f' до {result.next_assignment_month} (не включно)' if result.next_assignment_month else ''
            summary.set_text(f'{captions[result.old_account.account_id]} → {caption}\n'
                             f'З {result.effective_month}{interval}')
            summary.set_visible(True)
            preview = result
            confirm.set_enabled(True)

        def submit() -> None:
            if preview is not None:
                workflows.confirm_account_replacement(preview)

        def select_target() -> None:
            creating = not editor.selected('target')
            for key in ('title', 'provider', 'number'):
                editor.set_enabled(key, creating)
            invalidate()

        editor.action('Переглянути зміну', prepare, close=False)
        confirm = editor.action('Підтвердити заміну', submit)
        for key in ('month', 'title', 'number', 'provider'):
            editor.watch(key, invalidate)
        editor.watch('target', select_target)
        select_target()
        return editor
