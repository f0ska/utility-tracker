from constants import SERVICE_PREFIX_MAP, STATUS_LABELS
from core.repository import UtilityRepository
from core.billing import BillingPlan, FixedCharge, MeteredCharge, calculate_bill
from datetime import datetime

class UtilityCalculator:
    """Contains business logic for calculating utility costs based on readings and tariffs."""
    
    @staticmethod
    def calculate_electricity(current_day, current_night, prev_day, prev_night, tariff_day, tariff_night):
        """Calculates electricity costs using night/day rates."""
        if current_day is None or current_night is None:
            return 0.0
        
        prev_d = prev_day if prev_day is not None else current_day
        prev_n = prev_night if prev_night is not None else current_night
        
        result = calculate_bill(BillingPlan.from_lines(metered=[
            MeteredCharge("day", current_day, prev_d, tariff_day),
            MeteredCharge("night", current_night, prev_n, tariff_night),
        ]))
        return float(result.total)
    
    @staticmethod
    def calculate_gas(current_reading, prev_reading, tariff):
        """Calculates gas consumption cost."""
        if current_reading is None or prev_reading is None:
            return 0.0
        
        result = calculate_bill(BillingPlan.from_lines(metered=[
            MeteredCharge("gas", current_reading, prev_reading, tariff),
        ]))
        return float(result.total)
    
    @staticmethod
    def calculate_gas_distribution(volume, tariff):
        """Calculates gas distribution (transportation) cost."""
        if volume is None or tariff is None:
            return 0.0
        result = calculate_bill(BillingPlan.from_lines(metered=[
            MeteredCharge("gas_distribution", volume, 0, tariff),
        ]))
        return float(result.total)
    
    @staticmethod
    def calculate_water(current_reading, prev_reading, tariff_supply, tariff_drainage, tariff_subscription):
        """Calculates water supply, drainage, and subscription costs."""
        if current_reading is None or prev_reading is None:
            return 0.0
        
        result = calculate_bill(BillingPlan.from_lines(
            metered=[
                MeteredCharge("water_supply", current_reading, prev_reading, tariff_supply),
                MeteredCharge("water_drainage", current_reading, prev_reading, tariff_drainage),
            ],
            fixed=[FixedCharge("water_subscription", tariff_subscription)],
        ))
        return float(result.total)
    
    @staticmethod
    def calculate_garbage(tariff):
        """Calculates garbage disposal cost (flat fee)."""
        if tariff is None:
            return 0.0
        result = calculate_bill(BillingPlan.from_lines(
            fixed=[FixedCharge("garbage", tariff)],
        ))
        return float(result.total)

    @classmethod
    def calculate_all(cls, current_data, previous_data=None):
        """
        Compute all calculated fields from current and previous period data.

        The calculation is independent of persistence and returns a new dict,
        leaving both inputs unchanged.
        """
        result = current_data.copy()
        prev = previous_data or {}
        
        # Electricity
        if result.get('elec_day_reading') is not None and result.get('elec_night_reading') is not None:
            prev_day = prev.get('elec_day_reading')
            prev_night = prev.get('elec_night_reading')
            result['elec_calculated'] = cls.calculate_electricity(
                result['elec_day_reading'],
                result['elec_night_reading'],
                prev_day,
                prev_night,
                result['elec_day_tariff'],
                result['elec_night_tariff']
            )
        else:
            result['elec_calculated'] = 0.0

        # Gas
        if result.get('gas_reading') is not None:
            prev_gas = prev.get('gas_reading')
            result['gas_calculated'] = cls.calculate_gas(
                result['gas_reading'],
                prev_gas,
                result['gas_tariff']
            )
        else:
            result['gas_calculated'] = 0.0
            
        # Gas Dist
        if result.get('gas_dist_volume') is not None:
            result['gas_dist_calculated'] = cls.calculate_gas_distribution(
                result['gas_dist_volume'],
                result['gas_dist_tariff']
            )
        else:
            result['gas_dist_calculated'] = 0.0

        # Water
        if result.get('water_reading') is not None:
            prev_water = prev.get('water_reading')
            result['water_calculated'] = cls.calculate_water(
                result['water_reading'],
                prev_water,
                result['water_supply_tariff'],
                result['water_drainage_tariff'],
                result['water_sub_tariff']
            )
        else:
            result['water_calculated'] = 0.0

        # Garbage
        result['garbage_calculated'] = cls.calculate_garbage(
            result['garbage_tariff']
        )
        
        return result


class UtilityService:
    """Service layer handling transactional operations and business features."""

    def __init__(self, repository: UtilityRepository):
        self.repository = repository

    def register_readings(self, period, elec_day, elec_night, gas, water, gas_dist_volume=None):
        """
        Creates or updates a reading entry for a period. Automatically fetches current tariffs 
        and calculates programmatic costs.
        """
        # Fetch current tariffs
        tariffs = self.repository.get_tariffs()
        
        # Check if record already exists to preserve existing fields
        existing = self.repository.get_period(period) or {}
        
        # Set up dictionary for saving
        reading_data = {
            'period': period,
            
            # Electricity
            'elec_day_reading': elec_day,
            'elec_night_reading': elec_night,
            'elec_day_tariff': existing.get('elec_day_tariff') or tariffs.get('electricity_day', 0.0),
            'elec_night_tariff': existing.get('elec_night_tariff') or tariffs.get('electricity_night', 0.0),
            
            # Gas
            'gas_reading': gas,
            'gas_tariff': existing.get('gas_tariff') or tariffs.get('gas', 0.0),
            
            # Gas Dist
            'gas_dist_volume': gas_dist_volume if gas_dist_volume is not None else (existing.get('gas_dist_volume') or tariffs.get('gas_distribution_volume', 70.66)),
            'gas_dist_tariff': existing.get('gas_dist_tariff') or tariffs.get('gas_distribution', 0.0),
            
            # Water
            'water_reading': water,
            'water_supply_tariff': existing.get('water_supply_tariff') or tariffs.get('water_supply', 0.0),
            'water_drainage_tariff': existing.get('water_drainage_tariff') or tariffs.get('water_drainage', 0.0),
            'water_sub_tariff': existing.get('water_sub_tariff') or tariffs.get('water_subscription', 0.0),
            
            # Garbage
            'garbage_tariff': existing.get('garbage_tariff') or tariffs.get('garbage', 0.0)
        }
        
        # Merge other existing fields to avoid overwriting them
        for k, v in existing.items():
            if k not in reading_data:
                reading_data[k] = v

        for prefix in ("elec", "gas", "gas_dist", "water", "garbage"):
            reading_data[f"{prefix}_paid"] = reading_data.get(f"{prefix}_paid") or 0.0
            reading_data[f"{prefix}_paid_status"] = reading_data.get(f"{prefix}_paid_status") or 0

        # Perform calculations
        previous = self.repository.get_previous_period(period)
        calculated_data = UtilityCalculator.calculate_all(reading_data, previous)
        
        # Save to DB
        self.repository.save_period(calculated_data)
        return calculated_data

    def update_single_tariff_and_recalculate(self, service_name, value, recalculate_unpaid=True):
        """Updates a tariff and optionally recalculates all unpaid periods."""
        # Map service_name to corresponding fields in legacy period records.
        tariff_mappings = {
            'electricity_day': ('elec_day_tariff', 'elec_paid_status'),
            'electricity_night': ('elec_night_tariff', 'elec_paid_status'),
            'gas': ('gas_tariff', 'gas_paid_status'),
            'gas_distribution': ('gas_dist_tariff', 'gas_dist_paid_status'),
            'water_supply': ('water_supply_tariff', 'water_paid_status'),
            'water_drainage': ('water_drainage_tariff', 'water_paid_status'),
            'water_subscription': ('water_sub_tariff', 'water_paid_status'),
            'garbage': ('garbage_tariff', 'garbage_paid_status')
        }
        
        if service_name not in tariff_mappings:
            return

        if not recalculate_unpaid:
            self.repository.update_tariff(service_name, value)
            return

        tariff_field, status_field = tariff_mappings[service_name]
        
        # 2. Get all unpaid readings
        unpaid = self.repository.get_unpaid_periods()
        recalculated = []
        for record in unpaid:
            # Check if this specific utility is unpaid (status = 0)
            if record.get(status_field) == 0:
                record[tariff_field] = value
                # Recalculate
                previous = self.repository.get_previous_period(record['period'])
                recalc_record = UtilityCalculator.calculate_all(record, previous)
                recalculated.append(recalc_record)
        self.repository.save_tariff_and_periods(service_name, value, recalculated)

    def mark_as_paid(self, period, service, choice, custom_amount=None):
        """
        Marks a specific service in a period as paid.
        Choices: 'calculated', 'billed', 'custom'
        """
        record = self.repository.get_period(period)
        if not record:
            return False
            
        prefix = SERVICE_PREFIX_MAP.get(service)
        
        if not prefix:
            return False
            
        calc_val = record.get(f"{prefix}_calculated") or 0.0
        billed_val = record.get(f"{prefix}_billed")
        
        if choice == 'calculated':
            paid_val = calc_val
        elif choice == 'billed':
            paid_val = billed_val if billed_val is not None else calc_val
        else: # custom
            paid_val = float(custom_amount) if custom_amount is not None else 0.0
            
        record[f"{prefix}_paid"] = paid_val
        record[f"{prefix}_paid_status"] = 1 # Paid
        record[f"{prefix}_paid_date"] = datetime.now().strftime("%Y-%m-%d")
        
        self.repository.save_period(record)
        return True

    def mark_as_prepaid_or_skip(self, period, service):
        """Marks a service in a period as Prepaid/Skipped (status 2)."""
        record = self.repository.get_period(period)
        if not record:
            return False
            
        prefix = SERVICE_PREFIX_MAP.get(service)
        
        if not prefix:
            return False
            
        record[f"{prefix}_paid"] = 0.0
        record[f"{prefix}_paid_status"] = 2 # Prepaid/Skip
        record[f"{prefix}_paid_date"] = datetime.now().strftime("%Y-%m-%d")
        
        self.repository.save_period(record)
        return True

    def get_reminders(self):
        """
        Generates reminders:
        1. Meter readings missing for the previous month (starting from 1st of current month).
        2. Payment deadline (starting from 15th of the month) if unpaid readings exist.
        """
        now = datetime.now()
        day_of_month = now.day
        
        # Calculate previous month period (YYYY-MM)
        if now.month == 1:
            prev_month = 12
            prev_year = now.year - 1
        else:
            prev_month = now.month - 1
            prev_year = now.year
        prev_period = f"{prev_year:04d}-{prev_month:02d}"
        
        reminders = []
        
        # 1. Check if readings exist for the previous month
        prev_reading = self.repository.get_period(prev_period)
        
        missing_services = []
        if not prev_reading:
            missing_services = ["Світло", "Газ", "Вода"]
        else:
            if prev_reading.get('elec_day_reading') is None:
                missing_services.append("Світло")
            if prev_reading.get('gas_reading') is None:
                missing_services.append("Газ")
            if prev_reading.get('water_reading') is None:
                missing_services.append("Вода")
                
        if missing_services:
            reminders.append({
                'type': 'readings_missing',
                'title': 'Необхідно подати показники!',
                'message': f"Не введено показники за попередній період ({prev_period}) для: {', '.join(missing_services)}."
            })
        
        # 2. Check for unpaid bills (deadline 20th)
        unpaid = self.repository.get_unpaid_periods()
        if unpaid:
            if day_of_month >= 15:
                reminders.append({
                    'type': 'payment_due',
                    'title': 'Наближається термін оплати (до 20 числа)!',
                    'message': f"У вас є неоплачені комунальні послуги за попередні періоди."
                })
                
        return reminders

    def generate_messenger_text(self, period):
        """Generates a text report of readings for quick copying to messengers."""
        curr = self.repository.get_period(period)
        if not curr:
            return "Немає даних за цей період."
            
        prev = self.repository.get_previous_period(period)
        
        lines = [f"📊 Показники за {period}:"]
        
        # Elec
        if curr.get('elec_day_reading') is not None and curr.get('elec_night_reading') is not None:
            lines.append(f"⚡ Електрика: Ніч {curr['elec_night_reading']} | День {curr['elec_day_reading']}")
            if prev and prev.get('elec_day_reading') is not None:
                diff_d = curr['elec_day_reading'] - prev['elec_day_reading']
                diff_n = curr['elec_night_reading'] - prev['elec_night_reading']
                lines.append(f"   (спожито: ніч {diff_n:.1f} кВт, день {diff_d:.1f} кВт)")
                
        # Gas
        if curr.get('gas_reading') is not None:
            lines.append(f"🔥 Газ: {curr['gas_reading']}")
            if prev and prev.get('gas_reading') is not None:
                diff = curr['gas_reading'] - prev['gas_reading']
                lines.append(f"   (спожито: {diff:.1f} м³)")
                
        # Water
        if curr.get('water_reading') is not None:
            lines.append(f"💧 Вода: {curr['water_reading']}")
            if prev and prev.get('water_reading') is not None:
                diff = curr['water_reading'] - prev['water_reading']
                lines.append(f"   (спожито: {diff:.1f} м³)")
                
        return "\n".join(lines)
