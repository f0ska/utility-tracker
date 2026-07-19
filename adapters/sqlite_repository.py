import db


class SQLiteUtilityRepository:
    """SQLite adapter for utility business workflows."""

    def get_tariffs(self):
        return db.get_all_tariffs()

    def update_tariff(self, name, value):
        db.update_tariff(name, value)

    def get_period(self, period):
        return db.get_reading(period)

    def get_previous_period(self, period):
        return db.get_previous_reading(period)

    def save_period(self, data):
        db.save_reading(data)

    def get_unpaid_periods(self):
        return db.get_unpaid_readings()
