"""Check both optimizers on the shared scenarios and a small known optimum."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from energyhome.core import SearchLimitError, optimize_exact_small, optimize_greedy
from energyhome.dataio import load_scenario
from energyhome.domain import CyclicDevice, EnergyMeter, House, ScheduleConflictError

SCENARIOS = Path(__file__).resolve().parents[1] / 'config' / 'scenarios'


class TestW6Optimizers(unittest.TestCase):
    def test_shared_fixtures_save_four_uah_or_zero(self) -> None:
        for filename, saved in [('known_savings.json', 4.0), ('no_savings.json', 0.0)]:
            request = load_scenario(SCENARIOS / filename)
            for optimize in (optimize_greedy, optimize_exact_small):
                with self.subTest(filename=filename, method=optimize.__name__):
                    result = optimize(request)
                    self.assertAlmostEqual(result.savings.savings_uah, saved)
                    self.assertEqual(result.savings.baseline_energy_kwh,
                                     result.savings.optimized_energy_kwh)
                    self.assertIsNotNone(result.baseline_schedule)
                    result.schedule.validate(request.house, request.windows, request.period,
                                             request.step_minutes)

    def test_exact_can_improve_on_greedy_without_cutting_cycles(self) -> None:
        request = load_scenario(SCENARIOS / 'known_savings.json')
        start = datetime(2026, 10, 5, 6, 45, tzinfo=UTC)
        house = House('home', EnergyMeter('meter', 3),
                      [CyclicDevice('a', 1, 15, 0), CyclicDevice('b', 3, 15, 15)])
        request = replace(request, house=house, period=(start, start + timedelta(minutes=30)),
                          step_minutes=15, windows={})

        greedy = optimize_greedy(request)
        exact = optimize_exact_small(request)
        self.assertEqual(greedy.savings.optimized_cost_uah, 3.5)
        self.assertEqual(exact.savings.optimized_cost_uah, 2.5)
        self.assertEqual([run.device_id for run in exact.schedule], ['b', 'a'])
        self.assertEqual([run.duration for run in exact.schedule], [15, 15])
        self.assertEqual(len(exact.savings.moved_runs), 2)
        with self.assertRaisesRegex(SearchLimitError, '4 combinations'):
            optimize_exact_small(request, max_combinations=3)

    def test_impossible_fixture_reports_failure(self) -> None:
        request = load_scenario(SCENARIOS / 'impossible.json')
        for optimize in (optimize_greedy, optimize_exact_small):
            with self.subTest(method=optimize.__name__), self.assertRaises(ScheduleConflictError):
                optimize(request)
