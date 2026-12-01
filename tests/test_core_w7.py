from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from energyhome.core import DispatchPolicy, simulate_battery
from energyhome.domain import (
    BatterySpec,
    LoadProfile,
    SingleZoneTariff,
    TariffZone,
    TwoZoneTariff,
    ValidationError,
)


class TestBatterySimulationW7(unittest.TestCase):
    def setUp(self) -> None:
        self.utc = timezone.utc
        self.tariff = TwoZoneTariff(
            'two_zone', 'Day/Night', 'UTC',
            (
                TariffZone('night', 1380, 420, 2.0),
                TariffZone('day', 420, 1380, 4.0),
            ),
        )
        self.policy = DispatchPolicy(charge_below_rate=2.0, discharge_above_rate=4.0)

    def test_empty_and_full_battery_respect_soc_and_power_limits(self) -> None:
        day_start = datetime(2026, 10, 5, 10, 0, tzinfo=self.utc)
        day_load = LoadProfile([day_start, day_start + timedelta(hours=1)], [5.0, 5.0], 60)
        low_bat = BatterySpec(10.0, 1.0, 3.0, 4.0, 0.9, 0.8)

        res_empty = simulate_battery(day_load, self.tariff, low_bat, self.policy)
        self.assertEqual(res_empty.battery.discharge_kw, [0.8, 0.0])
        self.assertEqual(res_empty.battery.soc_kwh, [1.0, 0.0, 0.0])

        night_start = datetime(2026, 10, 5, 23, 0, tzinfo=self.utc)
        night_load = LoadProfile(
            [night_start, night_start + timedelta(hours=1)], [1.0, 1.0], 60,
        )
        nearly_full = BatterySpec(10.0, 9.5, 3.0, 4.0, 0.5, 0.8)

        res_full = simulate_battery(night_load, self.tariff, nearly_full, self.policy)
        self.assertEqual(res_full.battery.charge_kw, [1.0, 0.0])
        self.assertEqual(res_full.battery.soc_kwh, [9.5, 10.0, 10.0])

    def test_two_step_charge_discharge_accounts_for_both_efficiencies(self) -> None:
        t_night = datetime(2026, 10, 6, 6, 0, tzinfo=self.utc)
        t_day = datetime(2026, 10, 6, 7, 0, tzinfo=self.utc)
        load = LoadProfile([t_night, t_day], [0.0, 2.0], 60)
        battery = BatterySpec(10.0, 0.0, 2.0, 2.0, 0.8, 0.5)

        res = simulate_battery(load, self.tariff, battery, self.policy)
        self.assertEqual(res.battery.soc_kwh, [0.0, 1.6, 0.0])
        self.assertEqual(res.battery.charge_kw, [2.0, 0.0])
        self.assertEqual(res.battery.discharge_kw, [0.0, 0.8])
        self.assertEqual(res.cost_uah, 8.80)
        self.assertEqual(res.baseline_cost_uah, 8.00)
        self.assertEqual(res.net_savings_uah, -0.80)
        self.assertEqual(res.battery.timestamps, load.timestamps)
        self.assertEqual(res.battery.grid_import_kwh, [2.0, 1.2])
        self.assertEqual(res.battery.grid_export_kwh, [0.0, 0.0])
        self.assertEqual(res.battery.loss_kwh, [0.4, 0.8])
        self.assertEqual(res.cumulative_savings_uah, [-4.0, -0.80])

    def test_zero_load_no_simultaneous_flow_and_honest_terminal_soc(self) -> None:
        t_day = datetime(2026, 10, 6, 12, 0, tzinfo=self.utc)
        zero_load = LoadProfile([t_day], [0.0], 60)
        battery = BatterySpec(10.0, 5.0, 3.0, 3.0, 0.9, 0.9)

        res_zero = simulate_battery(zero_load, self.tariff, battery, self.policy)
        self.assertEqual(res_zero.battery.charge_kw, [0.0])
        self.assertEqual(res_zero.battery.discharge_kw, [0.0])
        self.assertEqual(res_zero.flows.grid_import_kwh, 0.0)

        day_load = LoadProfile([t_day], [2.0], 60)
        res_drain = simulate_battery(day_load, self.tariff, battery, self.policy)
        self.assertEqual(res_drain.cost_uah, 0.0)
        self.assertEqual(res_drain.restoration_cost_uah, 9.88)
        self.assertEqual(res_drain.net_savings_uah, -1.88)
        self.assertEqual(res_drain.cumulative_savings_uah, [-1.88])

    def test_solar_generation_surplus_exports_without_battery_discharge(self) -> None:
        t_noon = datetime(2026, 10, 6, 12, 0, tzinfo=self.utc)
        load = LoadProfile([t_noon], [1.5], 60)
        solar = LoadProfile([t_noon], [4.0], 60)
        battery = BatterySpec(10.0, 5.0, 3.0, 3.0, 0.95, 0.9)

        res = simulate_battery(load, self.tariff, battery, self.policy, generation=solar)
        self.assertEqual(res.battery.discharge_kw, [0.0])
        self.assertEqual(res.battery.soc_kwh, [5.0, 5.0])
        self.assertEqual(res.flows.grid_import_kwh, 0.0)
        self.assertEqual(res.flows.grid_export_kwh, 2.5)

    def test_invalid_policy_and_mismatched_generation_grid_raise_validation_error(self) -> None:
        t0 = datetime(2026, 10, 6, 10, 0, tzinfo=self.utc)
        load = LoadProfile([t0, t0 + timedelta(hours=1)], [1.0, 1.0], 60)
        battery = BatterySpec(10.0, 5.0, 3.0, 3.0, 0.9, 0.9)

        with self.assertRaises(ValidationError):
            simulate_battery(load, self.tariff, battery, DispatchPolicy(4.0, 4.0))
        with self.assertRaises(ValidationError):
            simulate_battery(load, self.tariff, battery, DispatchPolicy(5.0, 4.0))

        bad_solar = LoadProfile([t0], [1.0], 60)
        with self.assertRaises(ValidationError):
            simulate_battery(load, self.tariff, battery, self.policy, generation=bad_solar)

        shifted = LoadProfile([t0 + timedelta(hours=1), t0 + timedelta(hours=2)],
                              [1.0, 1.0], 60)
        with self.assertRaisesRegex(ValidationError, 'match load grid'):
            simulate_battery(load, self.tariff, battery, self.policy, generation=shifted)

        for threshold in (False, float('nan'), float('inf'), -1):
            with self.subTest(threshold=threshold), self.assertRaises(ValidationError):
                DispatchPolicy(threshold, 4.0)

    def test_energy_balance_is_checked_without_rounding_each_flow(self) -> None:
        night = datetime(2026, 10, 6, 23, tzinfo=self.utc)
        load = LoadProfile([night], [1.0000000024], 15)
        battery = BatterySpec(10.0, 0.0, 1.0000000024, 1.0, 1.0, 1.0)
        result = simulate_battery(load, self.tariff, battery, self.policy)
        self.assertEqual(result.flows.grid_import_kwh, 0.5000000012)
        self.assertEqual(result.battery.loss_kwh, [0.0])

    def test_restore_uses_actual_rate_when_threshold_was_never_available(self) -> None:
        start = datetime(2026, 10, 6, 12, tzinfo=self.utc)
        load = LoadProfile([start], [1.0], 60)
        battery = BatterySpec(10.0, 5.0, 3.0, 2.5, 0.95, 0.9)
        tariff = SingleZoneTariff('flat', 'Flat', 'UTC', 2.5)
        result = simulate_battery(load, tariff, battery, DispatchPolicy(0.0, 2.5))
        self.assertEqual(result.restoration_cost_uah, 2.92)
        self.assertEqual(result.net_savings_uah, -0.42)

    def test_signed_savings_round_half_up_at_half_kopeck(self) -> None:
        start = datetime(2026, 10, 6, 6, tzinfo=self.utc)
        tariff = TwoZoneTariff(
            'two_zone', 'Day/Night', 'UTC',
            (TariffZone('night', 1380, 420, 0.125), TariffZone('day', 420, 1380, 0.25)),
        )
        battery = BatterySpec(1.0, 0.0, 1.0, 1.0, 1.0, 1.0)
        policy = DispatchPolicy(0.125, 0.25)
        load = LoadProfile([start, start + timedelta(hours=1)], [0.0, 1.0], 60)
        result = simulate_battery(load, tariff, battery, policy)
        self.assertEqual(result.net_savings_uah, 0.13)
        self.assertEqual(result.cumulative_savings_uah, [-0.13, 0.13])
        empty = simulate_battery(LoadProfile([], [], 60), tariff, battery, policy)
        self.assertEqual(empty.battery.soc_kwh, [0.0])
        self.assertEqual(empty.cumulative_savings_uah, [])
