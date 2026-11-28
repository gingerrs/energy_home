"""Exact NumPy parity, cumulative units, tariff boundaries and benchmark guarantees."""

import importlib.util
import json
import math
import os
import random
import subprocess
import sys
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import numpy as np

from energyhome.core import (
    CostBreakdown, calculate_cost, calculate_cost_numpy, cumulative_cost,
    cumulative_energy, mean_price, merge_cost_breakdowns,
)
from energyhome.domain import LoadProfile, SingleZoneTariff, Tariff, TariffError, tariff_from_config

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = json.loads((ROOT / 'config/tariffs.json').read_text(encoding='utf-8'))['tariffs']
SPEC = importlib.util.spec_from_file_location('benchmark_core', ROOT / 'scripts/benchmark_core.py')
BENCHMARK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BENCHMARK)


def profile(powers, step=15, start=datetime(2026, 1, 15, tzinfo=UTC)):
    """Build a real domain profile on an elapsed UTC grid."""
    return LoadProfile((start + timedelta(minutes=step * i) for i in range(len(powers))),
                       powers, step)


class TestNumpyCore(unittest.TestCase):
    def setUp(self):
        self.tariffs = [tariff_from_config(name, REGISTRY) for name in REGISTRY]

    def assert_parity(self, load, tariff):
        expected = calculate_cost(load, tariff)
        actual = calculate_cost_numpy(load, tariff)
        self.assertIsInstance(actual, CostBreakdown)
        self.assertEqual(actual, expected)
        self.assertEqual(actual._raw_energy, expected._raw_energy)
        self.assertEqual(actual._raw_cost, expected._raw_cost)
        self.assertEqual(actual._tariff_config, expected._tariff_config)
        self.assertEqual(mean_price(actual), mean_price(expected))
        if load is not None and len(load):
            self.assertEqual(cumulative_energy(load)[-1], expected.energy_kwh)
            self.assertEqual(cumulative_cost(load, tariff)[-1], expected.total_cost)
        return actual

    def test_seeded_parity_all_tariffs_steps_and_both_dst_transitions(self):
        rng = random.Random(4226)
        for step in (1, 15, 60, 90):
            for start in (datetime(2026, 3, 28, 20, tzinfo=UTC),
                          datetime(2026, 10, 24, 20, tzinfo=UTC)):
                load = profile([round(rng.uniform(0, 7), 6) for _ in range(191)], step, start)
                for tariff in self.tariffs:
                    with self.subTest(step=step, start=start, tariff=tariff.tariff_id):
                        self.assert_parity(load, tariff)

    def test_hand_calculated_24_hours_with_zone_masks(self):
        load = profile([1] * 24, 60,
                       datetime(2026, 1, 14, 22, tzinfo=UTC))
        for tariff, money in zip(self.tariffs, (60, 50, 45)):
            result = self.assert_parity(load, tariff)
            self.assertEqual(result.energy_kwh, 24)
            self.assertEqual(result.total_cost, money)
        result = calculate_cost_numpy(load, self.tariffs[-1])
        self.assertEqual(result.zone_energy, {'night': 8, 'day': 11, 'peak': 5})

    def test_actual_local_zone_boundaries_winter_and_summer(self):
        for month in (1, 7):
            for hour, minute, zone in ((22, 59, 'day'), (23, 0, 'night'),
                                       (6, 59, 'night'), (7, 0, 'day')):
                local = datetime(2026, month, 15, hour, minute, tzinfo=ZoneInfo('Europe/Kyiv'))
                load = profile([1], 1, local.astimezone(UTC))
                result = self.assert_parity(load, self.tariffs[1])
                self.assertEqual(list(result.zone_energy), [zone])

    def test_empty_none_and_zero_return_typed_arrays_and_neutral_results(self):
        for load in (None, profile([]), profile([0] * 5)):
            for tariff in self.tariffs:
                self.assertEqual(self.assert_parity(load, tariff).total_cost, 0)
                for values in (cumulative_energy(load), cumulative_cost(load, tariff)):
                    self.assertEqual(values.dtype, np.float64)
                    self.assertEqual(values.shape, (len(load) if load is not None else 0,))
                    self.assertTrue(np.all(values == 0))

    def test_money_half_up_and_energy_rounding_ties(self):
        tariff = SingleZoneTariff('unit', 'Unit UAH/kWh', 'UTC', 1)
        for power in (.005, math.nextafter(.005, 0), math.nextafter(.005, math.inf),
                      .015, .145, .00005, .00015, 1e-100, 1e20):
            with self.subTest(power=power):
                self.assert_parity(profile([power], 60), tariff)
        self.assertEqual(calculate_cost_numpy(profile([.005], 60), tariff).total_cost, .01)

    def test_prefixes_round_exact_sums_instead_of_rounded_intervals(self):
        load = profile([.013] * 96)
        values = cumulative_cost(load, self.tariffs[0])
        self.assertEqual(values[-1], .78)
        self.assertAlmostEqual(sum(calculate_cost(profile([.013]), self.tariffs[0]).total_cost
                                   for _ in range(96)), .96)
        energy = cumulative_energy(load)
        for stop in (1, 2, 17, 95, 96):
            expected = calculate_cost(profile(load.power_kw[:stop]), self.tariffs[0])
            self.assertEqual(values[stop - 1], expected.total_cost)
            self.assertEqual(energy[stop - 1], expected.energy_kwh)
        np.testing.assert_array_equal(cumulative_energy(profile([1, 2, 0, 1])), [.25, .75, .75, 1])

    def test_zero_rate_and_tiny_nonzero_energy(self):
        tariff = SingleZoneTariff('free', 'Free', 'UTC', 0)
        result = self.assert_parity(profile([1e-6, 0], 1), tariff)
        self.assertEqual(result._raw_energy, {'single': Fraction(1, 60000000)})
        self.assertEqual(mean_price(result), 0)
        np.testing.assert_array_equal(cumulative_cost(profile([1, 2]), tariff), [0, 0])

    def test_rates_are_evaluated_per_instant_even_within_the_same_zone(self):
        class ChangingRate(Tariff):
            def zone_at(self, timestamp):
                return 'one'

            def rate_at(self, timestamp):
                return 1 if timestamp.minute < 30 else 3

        tariff = ChangingRate('changing', 'Time-dependent single zone', 'UTC')
        result = self.assert_parity(profile([1] * 4), tariff)
        self.assertEqual(result.total_cost, 2)
        np.testing.assert_array_equal(cumulative_cost(profile([1] * 4), tariff), [.25, .5, 1.25, 2])

    def test_tariff_errors_propagate_without_substitution(self):
        load = profile([1])
        tariff = self.tariffs[0]
        error = TariffError('Broken test tariff')
        for method in ('rate_at', 'zone_at'):
            with patch.object(tariff, method, side_effect=error):
                with self.assertRaises(TariffError) as caught:
                    calculate_cost_numpy(load, tariff)
                self.assertIs(caught.exception, error)
        with patch.object(tariff, 'rate_at', side_effect=error):
            with self.assertRaises(TariffError):
                cumulative_cost(load, tariff)

    def test_does_not_mutate_inputs_and_does_not_delegate_to_python_engine(self):
        load, tariff = profile([1, 2, 0, 1]), self.tariffs[-1]
        before = deepcopy(vars(load)), deepcopy(vars(tariff))
        expected = calculate_cost(load, tariff)
        with patch('energyhome.core.calculate_cost', side_effect=AssertionError('Python called')):
            self.assertEqual(calculate_cost_numpy(load, tariff), expected)
            cumulative_cost(load, tariff)[0] = 12345
            cumulative_energy(load)[0] = 12345
        self.assertEqual(before, (vars(load), vars(tariff)))
        self.assertEqual(cumulative_energy(load)[0], .25)

    def test_mixed_python_numpy_reducer_preserves_exact_totals(self):
        load = profile([.013] * 96)
        for tariff in self.tariffs:
            parts = [calculate_cost(profile(load.power_kw[:17]), tariff),
                     calculate_cost_numpy(profile(load.power_kw[17:], start=load.timestamps[17]),
                                          tariff)]
            actual = merge_cost_breakdowns(parts)
            expected = calculate_cost(load, tariff)
            self.assertEqual(actual, expected)
            self.assertEqual(actual._raw_cost, expected._raw_cost)

    def test_result_has_an_independent_tariff_snapshot(self):
        tariff = self.tariffs[-1]
        result = calculate_cost_numpy(profile([1]), tariff)
        before = deepcopy(result._tariff_config)
        tariff.name = 'Changed after calculation'
        self.assertEqual(result._tariff_config, before)


class TestCoreBenchmark(unittest.TestCase):
    def test_same_inputs_exactness_and_repeat_count(self):
        load = profile([0, 1, .013, .005])
        tariff = tariff_from_config('single', REGISTRY)
        calls = []
        reference = calculate_cost

        def checked(profile_arg, tariff_arg):
            self.assertIs(profile_arg, load)
            self.assertIs(tariff_arg, tariff)
            calls.append(profile_arg)
            return reference(profile_arg, tariff_arg)

        with patch.object(BENCHMARK, 'calculate_cost', side_effect=checked), \
                patch.object(BENCHMARK, 'calculate_cost_numpy', side_effect=checked):
            result = BENCHMARK.benchmark(load, tariff, 3)
        self.assertEqual(len(calls), 9)  # reference + 2 * (warm-up + 3 repeats)
        self.assertTrue(result['exact_totals_equal'])
        self.assertEqual(result['absolute_cost_error_uah'], 0)
        self.assertEqual({k: len(v) for k, v in result['samples_seconds'].items()},
                         {'python': 3, 'numpy': 3})
        self.assertTrue(all(v >= 0 for v in result['median_seconds'].values()))

    def test_mismatch_is_rejected_before_publishing_timings(self):
        tariff = tariff_from_config('single', REGISTRY)
        wrong = CostBreakdown(0, 999, 0, {}, {})
        with patch.object(BENCHMARK, 'calculate_cost_numpy', return_value=wrong):
            with self.assertRaisesRegex(AssertionError, 'differs'):
                BENCHMARK.benchmark(profile([1]), tariff, 2)

    def test_invalid_repeat_count(self):
        for repeats in (0, -1, True, 1.5):
            with self.subTest(repeats=repeats), self.assertRaises(ValueError):
                BENCHMARK.benchmark(profile([1]), tariff_from_config('single', REGISTRY), repeats)

    def test_script_entrypoint_and_argument_validation(self):
        script = str(ROOT / 'scripts/benchmark_core.py')
        for args, code in ((['--help'], 0), (['--years', '0'], 2),
                           (['--years', '7976'], 2), (['--repeats', '0'], 2)):
            result = subprocess.run([sys.executable, script, *args], cwd=ROOT,
                                    env=dict(os.environ, PYTHONUTF8='1'),
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertNotIn('Traceback', result.stderr)


if __name__ == '__main__':
    unittest.main()
