"""Verify the numerical contracts on the integrated W8 data and scenario fixtures."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import fsum
from pathlib import Path

from energyhome.analytics import daily_summaries, iter_daily_summaries
from energyhome.core import (
    DispatchPolicy,
    calculate_cost,
    calculate_cost_numpy,
    cumulative_cost,
    cumulative_energy,
    evaluate_schedule,
    optimize_exact_small,
    optimize_greedy,
    profile_metrics,
    schedule_profile,
    simulate_battery,
)
from energyhome.dataio import (
    QualityReport,
    SourceConfig,
    iter_clean_readings,
    load_demo_profile,
    load_domain_json,
    load_scenario,
)
from energyhome.domain import (
    AllowedWindow,
    CyclicDevice,
    EnergyMeter,
    House,
    LoadProfile,
    Schedule,
    ScheduleConflictError,
    ScheduledRun,
    SingleZoneTariff,
    TariffZone,
    ThermostaticDevice,
    TwoZoneTariff,
    ValidationError,
    tariffs_from_dict,
)

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / 'data/demo'
SCENARIOS = ROOT / 'config/scenarios'


class TestCoreW8(unittest.TestCase):
    """Check control totals, schedule feasibility and battery energy balance."""

    def test_demo_cost_metrics_and_streaming_agree(self) -> None:
        tariffs = tariffs_from_dict(load_domain_json(ROOT / 'config/tariffs.json'))
        cases = (
            ('meter_15min.csv', 15, 4, 1.0, 2.0, (2.50, 1.25, 1.00)),
            ('w7/empty.csv', 15, 0, 0.0, 0.0, (0.0, 0.0, 0.0)),
            ('w7/normal.csv', 15, 96, 22.1660, 3.8159129153440987, (55.41, 47.46, 42.98)),
            ('w7/peak.csv', 15, 96, 44.3660, 7.615912915344099, (110.91, 94.96, 85.98)),
            ('w7/low-load.csv', 15, 96, 4.4060, 0.7759129153440992, (11.01, 9.46, 8.58)),
            ('w7/historical-hourly.csv', 60, 192, 177.4372, 3.8143854160101496,
             (443.59, 379.75, 343.79)),
        )
        tariff_ids = ('single', 'two_zone', 'three_zone')

        for name, step, count, energy, peak, costs in cases:
            config = SourceConfig(step_minutes=step)
            profile = load_demo_profile(DEMO / name, config)
            for tariff_id, expected_cost in zip(tariff_ids, costs, strict=True):
                with self.subTest(fixture=name, tariff=tariff_id):
                    tariff = tariffs[tariff_id]
                    full = calculate_cost(profile, tariff)
                    numpy = calculate_cost_numpy(profile, tariff)
                    self.assertEqual((full.energy_kwh, full.total_cost), (energy, expected_cost))
                    self.assertEqual(full, numpy)
                    self.assertEqual(full._raw_energy, numpy._raw_energy)
                    self.assertEqual(full._raw_cost, numpy._raw_cost)

                    readings = iter_clean_readings(DEMO / name, QualityReport(), config,
                                                   chunk_size=17, mode='strict')
                    streamed = list(iter_daily_summaries(readings, tariff, step))
                    self.assertEqual(streamed, daily_summaries(profile, tariff))
                    self.assertEqual(sum(day.interval_count for day in streamed), count)
                    self.assertAlmostEqual(fsum(day.energy_kwh for day in streamed), energy)
                    self.assertEqual(sum(day.cost_uah for day in streamed),
                                     Decimal(str(expected_cost)))

                    metrics = profile_metrics(profile, tariff)
                    self.assertEqual(metrics.peak_kw, peak)
                    if profile is None:
                        self.assertEqual(metrics.mean_power_kw, 0.0)
                        self.assertIsNone(metrics.unevenness)
                        self.assertIsNone(metrics.mean_price)
                    else:
                        expected_mean = fsum(profile.power_kw) / count
                        self.assertAlmostEqual(metrics.mean_power_kw, expected_mean)
                        self.assertAlmostEqual(metrics.unevenness, peak / expected_mean)
                        weighted = fsum(power * tariff.rate_at(stamp) for stamp, power in profile)
                        self.assertAlmostEqual(metrics.mean_price,
                                               weighted / fsum(profile.power_kw))
                        self.assertEqual(cumulative_energy(profile)[-1], energy)
                        self.assertEqual(cumulative_cost(profile, tariff)[-1], expected_cost)

    def test_known_savings_reaches_the_hand_calculated_optimum(self) -> None:
        request = load_scenario(SCENARIOS / 'known_savings.json')
        for optimize in (optimize_greedy, optimize_exact_small):
            with self.subTest(method=optimize.__name__):
                result = optimize(request)
                result.schedule.validate(request.house, request.windows, request.period,
                                         request.step_minutes)
                self.assertEqual(tuple(result.schedule), (
                    ScheduledRun('washer', datetime(2026, 10, 5, 23, tzinfo=UTC), 60),
                ))
                self.assertEqual(result.savings.baseline_cost_uah, 19.60)
                self.assertEqual(result.savings.optimized_cost_uah, 15.60)
                self.assertEqual(result.savings.savings_uah, 4.00)
                self.assertIsNotNone(result.baseline_schedule)
                for schedule in (result.baseline_schedule, result.schedule):
                    self.assertAlmostEqual(schedule_profile(request, schedule).energy_kwh(), 5.6)

    def test_greedy_keeps_cheaper_baseline_before_rounding_to_cents(self) -> None:
        request = load_scenario(SCENARIOS / 'known_savings.json')
        start = datetime(2026, 10, 5, 6, 45, tzinfo=UTC)
        tariff = TwoZoneTariff('two_zone', 'Sub-cent prices', 'UTC', (
            TariffZone('night', 1380, 420, 2.0),
            TariffZone('day', 420, 1380, 2.004),
        ))
        house = House('home', EnergyMeter('meter', 3), [
            CyclicDevice('a', 1, 15, 15),
            CyclicDevice('b', 3, 15, 0),
        ])
        request = replace(request, house=house, tariff=tariff, windows={},
                          period=(start, start + timedelta(minutes=30)))

        result = optimize_greedy(request)
        self.assertEqual(result.schedule, result.baseline_schedule)
        self.assertEqual(result.savings.savings_uah, 0.0)
        self.assertEqual(result.savings.moved_runs, ())

        constrained = replace(request, windows={'a': AllowedWindow(0, 0)})
        result = optimize_greedy(constrained)
        self.assertNotEqual(result.schedule, result.baseline_schedule)
        result.schedule.validate(house, constrained.windows, constrained.period,
                                 constrained.step_minutes)

    def test_schedule_profile_rejects_incomplete_and_misaligned_cycles(self) -> None:
        request = load_scenario(SCENARIOS / 'known_savings.json')
        start = request.period[0]
        on_grid = ScheduledRun('washer', start, 60)
        invalid = (
            (),
            (on_grid, on_grid),
            (ScheduledRun('washer', start, 45),),
            (ScheduledRun('washer', start - timedelta(minutes=15), 60),),
            (ScheduledRun('washer', start + timedelta(minutes=1), 60),),
            (ScheduledRun('washer', request.period[1], 60),),
        )
        for runs in invalid:
            with self.subTest(runs=runs), self.assertRaises(ScheduleConflictError):
                schedule_profile(request, Schedule(runs, device_ids=('washer',)))
        with self.assertRaises(ValidationError):
            shortened = replace(request, period=(start, start + timedelta(minutes=59)))
            schedule_profile(shortened, Schedule((on_grid,), device_ids=('washer',)))

    def test_flat_tariff_has_no_savings_when_a_shift_changes_device_overlap(self) -> None:
        request = load_scenario(SCENARIOS / 'known_savings.json')
        start = request.period[0]
        house = House('home', EnergyMeter('meter', 1), [
            CyclicDevice('cycle', 0.0019999999999999996, 15, 0),
            ThermostaticDevice('thermo', 0.198, 0.5, 30),
        ])
        tariff = SingleZoneTariff('single', 'Flat', 'UTC', 2.50)
        request = replace(request, house=house, tariff=tariff, windows={},
                          period=(start, start + timedelta(minutes=30)))
        moved = Schedule([ScheduledRun('cycle', start + timedelta(minutes=15), 15)],
                         device_ids=('cycle', 'thermo'))

        savings = evaluate_schedule(request, moved)
        self.assertEqual((savings.baseline_cost_uah, savings.optimized_cost_uah), (0.12, 0.12))
        self.assertEqual(savings.savings_uah, 0.0)
        self.assertEqual((savings.baseline_energy_kwh, savings.optimized_energy_kwh), (0.05, 0.05))
        self.assertEqual(optimize_exact_small(request).savings.optimized_cost_uah, 0.12)

    def test_solar_battery_conserves_energy_and_reports_true_savings(self) -> None:
        load = load_demo_profile(DEMO / 'w7/historical-hourly.csv', SourceConfig(step_minutes=60))
        solar = load_demo_profile(DEMO / 'w7/solar-hourly.csv',
                                  SourceConfig(step_minutes=60, power_column='generation_kw'))
        self.assertIsNotNone(load)
        self.assertIsNotNone(solar)
        load = LoadProfile(load.timestamps[:len(solar)], load.power_kw[:len(solar)], 60)
        house = House.from_dict(load_domain_json(ROOT / 'config/house_battery.json'))
        tariff = tariffs_from_dict(load_domain_json(ROOT / 'config/tariffs.json'))['two_zone']
        battery = house.battery
        self.assertIsNotNone(battery)
        result = simulate_battery(load, tariff, battery, DispatchPolicy(1.25, 2.50), solar)
        state = result.battery
        self.assertEqual(state.timestamps, solar.timestamps)
        self.assertEqual(len(state.soc_kwh), len(solar) + 1)
        self.assertEqual(state.soc_kwh[0], battery.initial_soc_kwh)
        self.assertTrue(all(0 <= soc <= battery.capacity_kwh for soc in state.soc_kwh))
        for index, (_, power_kw) in enumerate(load):
            with self.subTest(interval=index):
                charge, discharge = state.charge_kw[index], state.discharge_kw[index]
                self.assertTrue(0 <= charge <= battery.charge_kw)
                self.assertTrue(0 <= discharge <= battery.discharge_kw)
                self.assertEqual(charge * discharge, 0)
                supplied = solar.power_kw[index] + discharge + state.grid_import_kwh[index]
                used = power_kw + charge + state.grid_export_kwh[index]
                self.assertAlmostEqual(supplied, used)
                change = state.soc_kwh[index + 1] - state.soc_kwh[index]
                self.assertAlmostEqual(change, charge * battery.eta_charge
                                       - discharge / battery.eta_discharge)
                self.assertAlmostEqual(charge - discharge - change, state.loss_kwh[index])
                self.assertGreaterEqual(state.loss_kwh[index], 0.0)

        flows = result.flows
        self.assertAlmostEqual(
            flows.generation_kwh + flows.grid_import_kwh,
            flows.load_kwh + flows.grid_export_kwh + fsum(state.loss_kwh)
            + state.soc_kwh[-1] - state.soc_kwh[0],
        )
        self.assertAlmostEqual(flows.grid_import_kwh, 22.227246403425973)
        self.assertAlmostEqual(flows.grid_export_kwh, 9.353040399156068)
        self.assertAlmostEqual(fsum(state.loss_kwh), 1.713157894736842)
        self.assertAlmostEqual(state.soc_kwh[-1], 8.55)
        self.assertEqual((result.baseline_cost_uah, result.cost_uah), (34.46, 29.78))
        self.assertEqual(result.restoration_cost_uah, 0.0)
        self.assertEqual(result.net_savings_uah, 4.67)
        self.assertEqual(result.cumulative_savings_uah[-1], 4.67)
