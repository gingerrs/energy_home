from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from energyhome.analytics import (
    DailySummary,
    battery_scenario_summary,
    build_annual_report,
    compare_schedule_summary,
    daily_summaries,
    pivot_day_hour,
    plot_daily_profile,
    plot_device_stack,
    plot_heatmap,
    plot_histogram,
    plot_savings_curve,
    profile_to_dataframe,
    weekly_summaries,
)
from energyhome.core import DispatchPolicy, optimize_exact_small, schedule_profile, simulate_battery
from energyhome.domain import (
    AllowedWindow,
    BatterySpec,
    CyclicDevice,
    EnergyMeter,
    House,
    LoadProfile,
    OptimizationRequest,
    Schedule,
    ScheduledRun,
    TariffZone,
    TwoZoneTariff,
)


class TestAnalyticsW8(unittest.TestCase):

    def setUp(self) -> None:
        self.tariff = TwoZoneTariff(
            tariff_id="two_zone",
            name="Двозонний",
            timezone_name="UTC",
            zones=(
                TariffZone("night", 0, 420, 2.16),
                TariffZone("day", 420, 1380, 4.32),
                TariffZone("night", 1380, 1440, 2.16),
            ),
        )
        self.start = datetime(2026, 1, 12, 0, 0, tzinfo=timezone.utc)

    def test_final_grouping_preserves_decimal_totals(self) -> None:
        days = [
            DailySummary(date(2026, 1, 12) + timedelta(days=i), 24, 10.125, Decimal("31.45"))
            for i in range(7)
        ]
        weeks = weekly_summaries(days)
        self.assertEqual(len(weeks), 1)
        self.assertEqual(weeks[0].days_count, 7)
        self.assertEqual(weeks[0].interval_count, 168)
        self.assertEqual(weeks[0].energy_kwh, 70.875)
        self.assertEqual(weeks[0].cost_uah, Decimal("220.15"))

    def test_empty_period_handling_and_error(self) -> None:
        self.assertEqual(daily_summaries(None, self.tariff), [])
        with self.assertRaisesRegex(ValueError, "No data in the selected period"):
            build_annual_report([], self.tariff)

    def test_savings_units_and_zero_energy_saving_on_shift(self) -> None:
        period_start = self.start + timedelta(hours=12)
        period_end = period_start + timedelta(hours=18)
        washer = CyclicDevice("washer", power_kw=2.0, cycle_minutes=60, start_minute=0)
        house = House("h1", EnergyMeter("m1", max_power_kw=5.0), [washer])
        req = OptimizationRequest(
            house=house,
            tariff=self.tariff,
            period=(period_start, period_end),
            step_minutes=60,
            windows={"washer": AllowedWindow(0, 900)},
        )
        opt = optimize_exact_small(req)
        base_sched = Schedule(
            [ScheduledRun("washer", period_start, 60)],
            device_ids=["washer"],
        )
        before_prof = schedule_profile(req, base_sched)
        after_prof = schedule_profile(req, opt.schedule)

        sched_df = compare_schedule_summary(before_prof, after_prof, opt.savings)
        self.assertEqual(sched_df.attrs["units"]["cost_uah"], "UAH")
        self.assertEqual(sched_df.attrs["units"]["energy_kwh"], "kWh")
        self.assertGreater(sched_df.loc["savings", "cost_uah"], 0.0)
        self.assertEqual(sched_df.loc["savings", "energy_kwh"], 0.0)

        timestamps = [self.start + timedelta(hours=h) for h in range(24)]
        base_powers = [0.5] * 24
        base_powers[10] = 2.5
        base_powers[11] = 2.5
        load = LoadProfile(timestamps, base_powers, 60)

        battery = BatterySpec(
            capacity_kwh=5.0,
            initial_soc_kwh=1.0,
            charge_kw=2.0,
            discharge_kw=2.0,
            eta_charge=0.95,
            eta_discharge=0.95,
        )
        policy = DispatchPolicy(charge_below_rate=2.5, discharge_above_rate=4.0)
        bat_res = simulate_battery(load, self.tariff, battery, policy)
        bat_df = battery_scenario_summary(bat_res)
        self.assertEqual(bat_df.attrs["units"]["cost_uah"], "UAH")
        self.assertEqual(bat_df.attrs["units"]["grid_import_kwh"], "kWh")
        self.assertIn("delta", bat_df.index)

    def test_four_plot_types_render_and_save_headless(self) -> None:
        timestamps = [self.start + timedelta(hours=h) for h in range(24)]
        powers = [1.0 + (h % 4) * 0.5 for h in range(24)]
        frame = profile_to_dataframe(
            list(zip(timestamps, powers)), step_minutes=60, timezone_name="UTC"
        )
        pivot = pivot_day_hour(frame, timezone_name="UTC")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [
                root / "daily.png",
                root / "stack.png",
                root / "heatmap.png",
                root / "hist.png",
                root / "savings.png",
            ]
            plot_daily_profile(timestamps, powers, self.tariff, output_path=paths[0],
                               step_minutes=60)
            plot_device_stack(
                timestamps, total_power_kw=powers, output_path=paths[1], step_minutes=60
            )
            plot_heatmap(pivot, output_path=paths[2])
            plot_histogram(powers, output_path=paths[3])
            plot_savings_curve([0.0, 1.2, 2.5], timestamps=timestamps[:3], output_path=paths[4])

            for path in paths:
                self.assertTrue(path.exists())
                self.assertGreater(path.stat().st_size, 0)
    def test_battery_losses_exclude_energy_stored_at_end(self) -> None:
        root = Path(__file__).resolve().parents[1]
        from energyhome.cli import load_tariffs
        from energyhome.dataio import SourceConfig, load_demo_profile

        load = load_demo_profile(root / 'data/demo/w7/historical-hourly.csv',
                                 SourceConfig(step_minutes=60))
        battery = BatterySpec(6.0, 2.0, 2.0, 2.0, 0.95, 0.95)
        result = simulate_battery(load, load_tariffs(root / 'config/tariffs.json')['two_zone'],
                                  battery, DispatchPolicy(2.2, 2.5))
        loss = sum(result.battery.loss_kwh)
        stored = result.battery.soc_kwh[-1] - result.battery.soc_kwh[0]
        self.assertAlmostEqual(loss, 5.121052631578947)
        self.assertAlmostEqual(stored, 3.7)
        self.assertAlmostEqual(result.flows.battery_charge_kwh
                               - result.flows.battery_discharge_kwh, loss + stored)
        self.assertEqual(result.net_savings_uah, 45.97)

    def test_w8c_solar_control_matches_final_costs_and_flows(self) -> None:
        root = Path(__file__).resolve().parents[1]
        from energyhome.cli import load_tariffs
        from energyhome.dataio import SourceConfig, load_demo_profile, load_domain_json
        from energyhome.domain import House

        history = load_demo_profile(root / 'data/demo/w7/historical-hourly.csv',
                                    SourceConfig(step_minutes=60))
        solar = load_demo_profile(root / 'data/demo/w7/solar-hourly.csv',
                                  SourceConfig(step_minutes=60, power_column='generation_kw'))
        load = LoadProfile(history.timestamps[:len(solar)], history.power_kw[:len(solar)], 60)
        house = House.from_dict(load_domain_json(root / 'config/house_battery.json'))
        result = simulate_battery(load, load_tariffs(root / 'config/tariffs.json')['two_zone'],
                                  house.battery, DispatchPolicy(1.25, 2.50), solar)
        self.assertEqual((result.baseline_cost_uah, result.cost_uah, result.net_savings_uah),
                         (34.46, 29.78, 4.67))
        self.assertAlmostEqual(sum(result.battery.loss_kwh), 1.713157894736842)
        table = battery_scenario_summary(result)
        self.assertAlmostEqual(table.loc['no_battery', 'grid_import_kwh'], 16.964089, places=5)
        self.assertAlmostEqual(table.loc['battery', 'grid_import_kwh'], 22.227246, places=5)
