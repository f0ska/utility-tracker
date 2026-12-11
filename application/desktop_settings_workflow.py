
from application.desktop_household_contract import HouseholdDefaultsForm, SharedPlanForm
from core.households import HouseholdConflictError


class DesktopHouseholdSettingsWorkflow:
    """Shared-plan previews retain initiating context and show every consumer."""
    def __init__(self, selection, storage, tariffs):
        self.selection = selection
        self.storage = storage
        self.tariffs = tariffs
        self._previews = {}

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

    def defaults_form(self, service_id):
        household = self.selection.require_context(self.selection.context)
        revision, values = self.storage.quantity_defaults(household, service_id)
        return HouseholdDefaultsForm(self.selection.context, service_id, revision, values)

    def submit_defaults(self, form, values):
        household = self.selection.require_context(form.context)
        self.storage.save_quantity_defaults(household, form.service_id, form.expected_revision, values)
