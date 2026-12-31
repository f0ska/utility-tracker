import re

from application.desktop.contract import (
    ConflictError,
    FieldProblem,
    ReportingOffsetForm,
    ValidationError,
)
from application.desktop.household_contract import SharedPlanForm
from core.households import HouseholdConflictError, HouseholdError


class DesktopHouseholdSettingsWorkflow:
    """Revision-aware reporting settings and retained shared-plan previews."""
    def __init__(self, selection, storage, tariffs):
        self.selection = selection
        self.storage = storage
        self.tariffs = tariffs
        self._previews = {}

    def reporting_offset_form(self, provider_id: str | None = None) -> ReportingOffsetForm:
        offset = self.storage.reporting_offset(provider_id)
        return ReportingOffsetForm(provider_id, offset.days, offset.revision)

    def submit_reporting_offset(self, form: ReportingOffsetForm, text: str | None) -> ReportingOffsetForm:
        try:
            days = None
            if text is not None or form.provider_id is None:
                raw = '' if text is None else text.strip()
                if re.fullmatch(r'[+-]?[0-9]+', raw) is None:
                    raise ValueError
                days = int(raw)
        except ValueError:
            message = 'Вкажіть цілу кількість днів.'
            raise ValidationError(message, (FieldProblem('reporting_offset', message),)) from None

        try:
            updated = self.storage.save_reporting_offset(days, form.revision, provider_id=form.provider_id)
        except HouseholdConflictError as error:
            raise ConflictError(str(error)) from error
        except HouseholdError as error:
            message = str(error)
            raise ValidationError(message, (FieldProblem('reporting_offset', message),)) from error
        return ReportingOffsetForm(form.provider_id, updated.days, updated.revision)

    def invalidate_confirmations(self):
        for token in self._previews:
            self.tariffs.cancel(token)
        self._previews.clear()

    def _plan_context(self, context):
        if context != self.selection.context:
            raise HouseholdConflictError('Workspace selection changed; reopen the form')

    def plan_form(self, plan_id):
        self._plan_context(self.selection.context)
        return SharedPlanForm(self.selection.context, self.storage.get_plan(plan_id))

    def preview_plan(self, form, edits):
        self._plan_context(form.context)
        preview = self.tariffs.preview(form.context, form.plan.plan_id, form.plan.revision, edits)
        self._previews[preview.token] = preview
        return preview

    def confirm_plan(self, preview, correct_all=False):
        self._plan_context(preview.context)
        return self.tariffs.confirm(preview.context, preview.token, correct_all)

    def cancel_plan(self, preview):
        self._plan_context(preview.context)
        self.tariffs.cancel(preview.token)

    def copy_plan(self, form, name):
        self._plan_context(form.context)
        return self.storage.copy_plan(form.plan.plan_id, name, form.plan.revision)
