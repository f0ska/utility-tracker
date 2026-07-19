from copy import deepcopy


class InMemoryUtilityRepository:
    """In-memory adapter used by application-core tests."""

    def __init__(self, periods=(), tariffs=None):
        self._periods = {item["period"]: deepcopy(item) for item in periods}
        self._tariffs = dict(tariffs or {})

    def get_tariffs(self):
        return dict(self._tariffs)

    def update_tariff(self, name, value):
        self._tariffs[name] = value

    def save_tariff_and_periods(self, name, value, periods):
        new_periods = deepcopy(self._periods)
        for period in periods:
            if not period.get("period"):
                raise ValueError("period data must include a non-empty period")
            new_periods[period["period"]] = deepcopy(period)
        self._tariffs[name] = value
        self._periods = new_periods

    def get_period(self, period):
        item = self._periods.get(period)
        return deepcopy(item) if item is not None else None

    def get_previous_period(self, period):
        candidates = [key for key in self._periods if key < period]
        return self.get_period(max(candidates)) if candidates else None

    def save_period(self, data):
        if not data.get("period"):
            raise ValueError("period data must include a non-empty period")
        self._periods[data["period"]] = deepcopy(data)

    def get_unpaid_periods(self):
        prefixes = ("elec", "gas", "gas_dist", "water", "garbage")
        return [
            deepcopy(item)
            for _, item in sorted(self._periods.items(), reverse=True)
            if any(item.get(f"{prefix}_paid_status", 0) == 0 for prefix in prefixes)
        ]
