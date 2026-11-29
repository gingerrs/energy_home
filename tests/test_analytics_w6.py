"""W6-D: weighted local pivots, explicit missing values and cost versus energy savings."""

import json
import unittest
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal

from energyhome.analytics import (
    compare_schedule_summary, group_day_hour, pivot_day_hour, pivot_device_day,
    profile_to_dataframe,
)
from energyhome.core import calculate_cost
from energyhome.domain import CyclicDevice, LoadProfile, SavingsResult, tariff_from_config

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = json.loads((ROOT / 'tests/fixtures/w6_shifted_cycle.json').read_text(encoding='utf-8'))
REGISTRY = json.loads((ROOT / 'config/tariffs.json').read_text(encoding='utf-8'))['tariffs']


def make_profile(powers, start=datetime(2026, 1, 15, tzinfo=UTC), step=15):
    """Create a valid full-period profile on an elapsed UTC grid."""
    return LoadProfile((start + timedelta(minutes=step * i) for i in range(len(powers))),
                       powers, step)


class TestLocalPivots(unittest.TestCase):
    def test_grouped_mean_pivot_and_energy_conservation_on_real_w5_frame(self):
        frame = profile_to_dataframe(make_profile([1, 2, 0, 1, 2, 4, 0, 2]))
        grouped = group_day_hour(frame)
        table = pivot_day_hour(frame)
        self.assertEqual(table.index.name, 'date')
        self.assertEqual(table.columns.name, 'hour')
        self.assertEqual(table.columns.tolist(), list(range(24)))
        self.assertEqual(table.loc[date(2026, 1, 15), [2, 3]].tolist(), [1, 2])
        self.assertEqual(grouped.energy_kwh.sum(), 3)
        self.assertEqual(table.sum().sum(), grouped.mean_power_kw.sum())
        for (day, hour), row in grouped.iterrows():
            self.assertEqual(table.loc[day, hour] * row.observed_hours, row.energy_kwh)
        self.assertFalse(table.isna().any().any())
        self.assertEqual(table.attrs['unit'], 'kW')

    def test_intervals_crossing_hour_and_midnight_are_split(self):
        start = datetime(2026, 1, 15, 23, 50, tzinfo=UTC)
        frame = profile_to_dataframe(make_profile([2, 8], start), timezone_name='UTC')
        grouped = group_day_hour(frame, 'UTC')
        self.assertAlmostEqual(grouped.loc[(date(2026, 1, 15), 23), 'energy_kwh'], 1 / 3)
        self.assertAlmostEqual(grouped.loc[(date(2026, 1, 16), 0), 'energy_kwh'], 13 / 6)
        self.assertAlmostEqual(grouped.loc[(date(2026, 1, 16), 0), 'mean_power_kw'], 6.5)
        table = pivot_day_hour(frame, 'UTC')
        self.assertAlmostEqual(table.loc[date(2026, 1, 16), 0], 6.5)
        devices = pivot_device_day({'heater': frame}, 'UTC')
        np.testing.assert_allclose(devices.loc['heater'].to_numpy(), [1 / 3, 13 / 6])
        self.assertAlmostEqual(devices.sum().sum(), 2.5)

    def test_device_totals_missing_combinations_and_full_date_range(self):
        first = profile_to_dataframe(make_profile([1, 1]))
        last = profile_to_dataframe(make_profile([4], datetime(2026, 1, 17, tzinfo=UTC)))
        empty = profile_to_dataframe([])
        table = pivot_device_day({'washer': first, 'heater': last, 'unused': empty})
        self.assertEqual(table.columns.tolist(), [date(2026, 1, d) for d in (15, 16, 17)])
        self.assertEqual(table.index.tolist(), ['washer', 'heater', 'unused'])
        self.assertEqual(table.loc['washer'].tolist(), [.5, 0, 0])
        self.assertEqual(table.loc['heater'].tolist(), [0, 0, 1])
        self.assertEqual(table.loc['unused'].tolist(), [0, 0, 0])
        self.assertEqual(table.sum().sum(), first.energy_kwh.sum() + last.energy_kwh.sum())
        self.assertFalse(table.isna().any().any())
        self.assertEqual(table.attrs['unit'], 'kWh')

    def test_spring_and_fall_days_keep_23_and_25_hours_and_both_folds(self):
        for start, count, missing_hour in ((datetime(2026, 3, 28, 22, tzinfo=UTC), 92, 3),
                                            (datetime(2026, 10, 24, 21, tzinfo=UTC), 100, None)):
            frame = profile_to_dataframe(make_profile([1] * count, start))
            grouped = group_day_hour(frame)
            table = pivot_day_hour(frame)
            self.assertEqual(grouped.energy_kwh.sum(), count / 4)
            self.assertEqual(grouped.observed_hours.sum(), count / 4)
            self.assertEqual(table.shape, (1, 24))
            self.assertEqual(pivot_device_day({'device': frame}).sum().sum(), count / 4)
            if missing_hour is not None:
                self.assertEqual(table.iloc[0, missing_hour], 0)
            else:
                self.assertEqual(grouped.loc[(date(2026, 10, 25), 3), 'observed_hours'], 2)
                self.assertEqual(table.iloc[0, 3], 1)

    def test_repeated_hour_uses_coverage_weight_instead_of_mean_of_hour_means(self):
        readings = [(datetime(2026, 10, 25, 0, 0, tzinfo=UTC), 2),
                    (datetime(2026, 10, 25, 0, 15, tzinfo=UTC), 2),
                    (datetime(2026, 10, 25, 1, 0, tzinfo=UTC), 8)]
        frame = profile_to_dataframe(readings)
        row = group_day_hour(frame).loc[(date(2026, 10, 25), 3)]
        self.assertEqual(row.energy_kwh, 3)
        self.assertEqual(row.observed_hours, .75)
        self.assertEqual(row.mean_power_kw, 4)  # Not the unweighted hourly mean 5.
        self.assertEqual(pivot_day_hour(frame).iloc[0, 3], 4)

    def test_stale_calendar_columns_are_recomputed_from_index_and_requested_zone(self):
        frame = profile_to_dataframe(make_profile([2], datetime(2026, 1, 15, 23, 45, tzinfo=UTC)))
        frame[['date', 'hour', 'day_of_week']] = ['wrong', -99, -99]
        local = pivot_day_hour(frame)
        utc = pivot_day_hour(frame, 'UTC')
        self.assertEqual(local.index.tolist(), [date(2026, 1, 16)])
        self.assertEqual(utc.index.tolist(), [date(2026, 1, 15)])
        self.assertEqual(local.iloc[0, 1], 2)
        self.assertEqual(utc.iloc[0, 23], 2)

    def test_explicit_missing_policy_gaps_and_real_zero(self):
        start = datetime(2026, 1, 15, tzinfo=UTC)
        frame = profile_to_dataframe([(start, 0), (start + timedelta(days=2), 4)])
        grouped = group_day_hour(frame, 'UTC')
        self.assertEqual(grouped.loc[(date(2026, 1, 15), 0), 'observed_hours'], .25)
        self.assertEqual(grouped.loc[(date(2026, 1, 16), 0), 'observed_hours'], 0)
        table = pivot_day_hour(frame, 'UTC')
        self.assertTrue((table.loc[date(2026, 1, 16)] == 0).all())
        self.assertEqual(table.loc[date(2026, 1, 17), 0], 4)

    def test_empty_and_all_zero_shapes_are_deterministic(self):
        empty = profile_to_dataframe([])
        self.assertEqual(group_day_hour(empty).shape, (0, 3))
        self.assertEqual(pivot_day_hour(empty).shape, (0, 24))
        self.assertEqual(pivot_device_day({}).shape, (0, 0))
        self.assertEqual(pivot_device_day({'empty': empty}).shape, (1, 0))
        zeros = profile_to_dataframe(make_profile([0] * 4))
        self.assertFalse(group_day_hour(zeros).isna().any().any())
        self.assertTrue((pivot_day_hour(zeros) == 0).all().all())

    def test_havana_midnight_transitions_keep_energy_in_the_actual_local_hour(self):
        zone = 'America/Havana'
        cases = [(datetime(2024, 11, 3, 4, 15, tzinfo=UTC), 90, 0, 3.0),
                 (datetime(2024, 3, 10, 5, 15, tzinfo=UTC), 15, 1, 0.5)]
        for start, step, hour, energy in cases:
            with self.subTest(start=start):
                frame = profile_to_dataframe([(start, 2)], step_minutes=step)
                by_hour = group_day_hour(frame, zone)
                self.assertEqual(list(by_hour.index.get_level_values('hour')), [hour])
                self.assertAlmostEqual(by_hour.energy_kwh.sum(), energy)
                self.assertAlmostEqual(pivot_device_day({'meter': frame}, zone).sum().sum(), energy)

    def test_rejects_invalid_schema_metadata_numbers_and_inconsistent_energy(self):
        frame = profile_to_dataframe(make_profile([1, 2]))
        cases = [frame.drop(columns='energy_kwh'), frame.tz_localize(None)]
        for step in (None, 0, True, 1.5, -15):
            bad = frame.copy()
            bad.attrs['step_minutes'] = step
            cases.append(bad)
        for value in (float('nan'), float('inf'), -1):
            bad = frame.copy()
            bad.iloc[0, bad.columns.get_loc('power_kw')] = value
            cases.append(bad)
        cases.extend([frame.assign(power_kw=True), frame.assign(power_kw='1'),
                      frame.assign(power_kw=1 + 1j), frame.assign(energy_kwh=999)])
        for bad in cases:
            with self.subTest(dtypes=bad.dtypes, attrs=bad.attrs):
                with self.assertRaises(ValueError):
                    pivot_day_hour(bad)
                with self.assertRaises(ValueError):
                    pivot_device_day({'invalid': bad})

    def test_rejects_overlapping_unordered_duplicate_and_missing_timestamps(self):
        frame = profile_to_dataframe(make_profile([1, 2]))
        cases = [frame.iloc[::-1], pd.concat([frame.iloc[:1], frame.iloc[:1]])]
        for index in (pd.DatetimeIndex([frame.index[0], pd.NaT]),
                      pd.DatetimeIndex([frame.index[0], frame.index[0] + timedelta(minutes=5)])):
            cases.append(frame.set_axis(index))
        for bad in cases:
            with self.subTest(index=bad.index), self.assertRaises(ValueError):
                group_day_hour(bad)
        for device_id in ('', ' ', 3):
            with self.subTest(device_id=device_id), self.assertRaises(ValueError):
                pivot_device_day({device_id: frame})

    def test_pivots_never_mutate_input_data_or_attrs(self):
        frame = profile_to_dataframe(make_profile([1, 2, 0, 1]))
        original = frame.copy(deep=True)
        attrs = dict(frame.attrs)
        group_day_hour(frame)
        pivot_day_hour(frame)
        pivot_device_day({'washer': frame})
        assert_frame_equal(frame, original)
        self.assertEqual(frame.attrs, attrs)

    def test_grouping_matches_an_independent_minute_oracle_across_timezones(self):
        cases = [(datetime(2026, 1, 15, 21, 37, tzinfo=UTC), 'Europe/Kyiv', 37),
                 (datetime(2026, 3, 29, 0, 37, tzinfo=UTC), 'Europe/Kyiv', 37),
                 (datetime(2026, 10, 25, 0, 37, tzinfo=UTC), 'Europe/Kyiv', 37),
                 (datetime(2026, 4, 4, 14, 37, tzinfo=UTC), 'Australia/Lord_Howe', 37),
                 (datetime(2026, 10, 3, 14, 37, tzinfo=UTC), 'Australia/Lord_Howe', 37),
                 (datetime(2026, 1, 15, 17, 37, tzinfo=UTC), 'Asia/Kathmandu', 37),
                 (datetime(2026, 4, 4, 14, 37, tzinfo=UTC), 'Australia/Lord_Howe', 1500),
                 (datetime(2026, 10, 3, 14, 37, tzinfo=UTC), 'Australia/Lord_Howe', 1500)]
        for start, zone, step in cases:
            load = make_profile([1.25, 0, 3, 2.75, .013, 4], start, step)
            expected = {}
            for stamp, power in load:
                for minute in range(step):
                    local = (stamp + timedelta(minutes=minute)).astimezone(ZoneInfo(zone))
                    key = local.date(), local.hour
                    energy, count = expected.get(key, (Fraction(0), 0))
                    expected[key] = energy + Fraction(str(power)) / 60, count + 1
            frame = profile_to_dataframe(load, timezone_name=zone)
            grouped = group_day_hour(frame, zone)
            daily = pivot_device_day({'device': frame}, zone)
            for key, (energy, count) in expected.items():
                with self.subTest(zone=zone, start=start, cell=key):
                    self.assertAlmostEqual(grouped.loc[key, 'energy_kwh'], float(energy))
                    self.assertAlmostEqual(grouped.loc[key, 'observed_hours'], count / 60)
                    self.assertAlmostEqual(grouped.loc[key, 'mean_power_kw'],
                                           float(energy * 60 / count))
            self.assertAlmostEqual(daily.sum().sum(), float(sum(v[0] for v in expected.values())))


class TestScheduleComparison(unittest.TestCase):
    def setUp(self):
        self.start = datetime.fromisoformat(FIXTURE['start'])
        self.before = make_profile(FIXTURE['before_power_kw'], self.start)
        self.after = make_profile(FIXTURE['after_power_kw'], self.start)
        self.tariff = tariff_from_config(FIXTURE['tariff_id'], REGISTRY)
        before_cost = calculate_cost(self.before, self.tariff).total_cost
        after_cost = calculate_cost(self.after, self.tariff).total_cost
        self.savings = SavingsResult(before_cost, after_cost, before_cost - after_cost, 50)

    def test_real_cyclic_model_fixture_cost_saving_preserves_energy(self):
        period = (self.start, self.start + timedelta(hours=4))
        for start_minute, load in ((0, self.before), (120, self.after)):
            device = CyclicDevice('washer', 2, 60, start_minute)
            self.assertEqual(list(device.profile_for(period, 15)), list(load))
        table = compare_schedule_summary(self.before, self.after, self.savings)
        self.assertEqual(table.to_dict(orient='index'),
                         {k: FIXTURE['expected'][k] for k in ('before', 'after', 'savings')})
        self.assertGreater(table.loc['savings', 'cost_uah'], 0)
        self.assertEqual(table.loc['savings', 'energy_kwh'], 0)
        self.assertEqual(self.savings.savings_percent, FIXTURE['expected']['savings_percent'])
        self.assertEqual(table.index.name, 'scenario')
        self.assertEqual(table.attrs['units']['energy_kwh'], 'kWh')

    def test_labelled_cycle_moves_energy_between_days_without_losing_it(self):
        before_frame = profile_to_dataframe(self.before)
        after_frame = profile_to_dataframe(self.after)
        before = pivot_device_day({'washer': before_frame})
        after = pivot_device_day({'washer': after_frame})
        self.assertEqual(before.loc['washer'].tolist(), [2, 0])
        self.assertEqual(after.loc['washer'].tolist(), [0, 2])
        self.assertEqual(before.sum().sum(), after.sum().sum())

    def test_signed_deltas_keep_cost_increase_energy_change_and_peak_change(self):
        table = compare_schedule_summary(self.after, self.before, SavingsResult(2.5, 5, -2.5, -100))
        self.assertEqual(table.loc['savings', 'cost_uah'], -2.5)
        before = make_profile([1, 1, 1, 1])
        after = make_profile([2, 0, 0, 0])
        table = compare_schedule_summary(before, after, SavingsResult(1, 2, -1, -100))
        self.assertEqual(table.loc['savings'].tolist(), [-1, .5, -1])

    def test_zero_empty_and_tiny_profiles_have_finite_metrics(self):
        for before in (make_profile([]), make_profile([0]), make_profile([1e-6])):
            table = compare_schedule_summary(before, before, SavingsResult(0, 0, 0, 0))
            self.assertTrue(np.isfinite(table.to_numpy()).all())
            self.assertEqual(table.loc['savings'].tolist(), [0, 0, 0])

    def test_rejects_incompatible_grids_and_unreliable_cost_dtos(self):
        wrong = [make_profile([1] * 16, self.start + timedelta(minutes=15)),
                 make_profile([1] * 16, self.start, 30), make_profile([1])]
        for after in wrong:
            with self.subTest(profile=after), self.assertRaisesRegex(ValueError, 'same period'):
                compare_schedule_summary(self.before, after, self.savings)
        for savings in (SavingsResult(5, 2.5, 99, 50), SavingsResult(-1, 1, -2, -200),
                        SavingsResult(float('nan'), 1, 1, 0),
                        SavingsResult(5, float('inf'), 0, 0), SavingsResult(True, 0, 1, 100)):
            with self.subTest(savings=savings), self.assertRaises(ValueError):
                compare_schedule_summary(self.before, self.after, savings)

    def test_comparison_does_not_mutate_profiles_or_savings(self):
        before, after = list(self.before), list(self.after)
        savings = self.savings
        compare_schedule_summary(self.before, self.after, savings)
        self.assertEqual(list(self.before), before)
        self.assertEqual(list(self.after), after)
        self.assertEqual(savings, self.savings)


if __name__ == '__main__':
    unittest.main()
