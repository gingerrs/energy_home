"""W6-E: optimization controller and CLI on the real W6-B scenarios.

Scenarios are loaded by the real `dataio.load_scenario` (W6-B) and checked by the
real `Schedule.validate` (W6-A). Only the W6-C optimizer is a stand-in until it lands.
"""

import io
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from queue import SimpleQueue
from unittest.mock import patch

from energyhome import cli, core, dataio, ui
from energyhome.domain import (
    CyclicDevice, EnergyError, OptimizationRequest, OptimizationResult, SavingsResult, Schedule,
    ScheduledRun,
)

SCENARIOS = Path(__file__).resolve().parents[1] / 'config' / 'scenarios'


def baseline(request: OptimizationRequest) -> Schedule:
    """Cycles at their configured start minutes, as the scenario describes them."""
    start = request.period[0]
    runs = [ScheduledRun(d.device_id, start + timedelta(minutes=d.start_minute), d.cycle_minutes)
            for d in request.house.devices if isinstance(d, CyclicDevice)]
    return Schedule(runs, device_ids=[d.device_id for d in request.house.devices])


class TestOptimizationController(unittest.TestCase):
    def setUp(self) -> None:
        self.calls: list[tuple[str, OptimizationRequest]] = []
        self.results: SimpleQueue[tuple[str, str]] = SimpleQueue()

    def stand_in(self, name: str, offset: int):
        """W6-C stand-in: move the washer to `offset` minutes and validate with W6-A."""
        def optimize(request: OptimizationRequest) -> OptimizationResult:
            self.calls.append((name, request))
            baseline(request).validate(request.house, request.windows, request.period,
                                       request.step_minutes)
            run = ScheduledRun('washer', request.period[0] + timedelta(minutes=offset), 60)
            schedule = Schedule([run], device_ids=[d.device_id for d in request.house.devices])
            schedule.validate(request.house, request.windows, request.period,
                              request.step_minutes)
            # Washer only, from the scenario description: 2 kWh at 4.0 -> 2.0 UAH/kWh.
            return OptimizationResult(schedule, SavingsResult(8.0, 4.0, 4.0, 50.0, 2.0, 2.0))
        return optimize

    def run_ui(self, scenario: str = 'known_savings.json', method: str = 'greedy',
               limit: str = '', **injected: object) -> tuple[str, str]:
        injected.setdefault('optimizers', {'greedy': self.stand_in('greedy', 660),
                                           'exact': self.stand_in('exact', 720)})
        path = str(SCENARIOS / scenario) if scenario else ''
        ui._run_optimization(self.results, path, method, limit, **injected)
        return self.results.get_nowait()

    def test_real_fixture_windows_limit_and_both_schedules(self) -> None:
        status, text = self.run_ui(limit='4.5')
        self.assertEqual(status, 'Оптимізацію завершено')
        name, request = self.calls[0]
        self.assertEqual((name, request.house.meter.max_power_kw), ('greedy', 4.5))
        self.assertEqual(dict(request.windows)['washer'].latest_minute, 900)
        self.assertIn('Вікна старту, хв від початку періоду: washer 0–900', text)
        self.assertIn('Початковий розклад:\n  washer: 2026-10-05T12:00:00+00:00 (60 хв)', text)
        self.assertIn('Новий розклад:\n  washer: 2026-10-05T23:00:00+00:00 (60 хв)', text)
        self.assertIn('Економія: 4.00 UAH (50.0%)', text)

    def test_method_choice_changes_the_call(self) -> None:
        self.run_ui(method='greedy')
        status, text = self.run_ui(method='exact')
        self.assertEqual([name for name, _ in self.calls], ['greedy', 'exact'])
        self.assertIn('Метод: exact', text)
        self.assertIn('2026-10-06T00:00:00+00:00', text)

    def test_limit_override_preserves_the_synthetic_marker(self) -> None:
        def load(path: Path) -> OptimizationRequest:
            request = dataio.load_scenario(path)
            request.house.synthetic = True
            return request

        status, _ = self.run_ui(limit='4.5', load=load)
        self.assertEqual(status, 'Оптимізацію завершено')
        self.assertIs(self.calls[0][1].house.synthetic, True)

    def test_impossible_limit_and_search_limit_states_hide_the_table(self) -> None:
        status, text = self.run_ui('impossible.json')
        self.assertEqual(status, 'Неможливий розклад')
        self.assertIn('House power limit exceeded', text)
        self.assertNotIn('Новий розклад', text)
        status, text = self.run_ui(limit='2.1')  # fridge 0.2 + washer 2.0 > 2.1 kW
        self.assertEqual(status, 'Неможливий розклад')
        self.assertNotIn('Новий розклад', text)

        class SearchLimitError(EnergyError):
            pass

        def too_big(_request: OptimizationRequest) -> OptimizationResult:
            raise SearchLimitError('120000 combinations > 10000')

        with patch.object(core, 'SearchLimitError', SearchLimitError, create=True):
            status, _ = self.run_ui(method='exact', optimizers={'exact': too_big})
        self.assertEqual(status, 'Перевищено межу перебору exact')
        self.assertEqual(self.run_ui(limit='abc')[0], 'Помилка')
        self.assertEqual(self.run_ui('missing.json')[0], 'Помилка')
        self.assertEqual(self.run_ui('')[1], 'Виберіть файл сценарію (JSON).')


class TestOptimizeCommand(unittest.TestCase):
    def test_cli_exit_codes(self) -> None:
        fake = lambda *_args, **_kwargs: 'Новий розклад:'  # noqa: E731
        with patch.object(cli, 'optimize_scenario', fake), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['optimize', '--scenario', 'small.json']), 0)
        self.assertIn('Новий розклад', out.getvalue())
        with self.assertLogs('energyhome.cli', 'ERROR'):
            missing = str(SCENARIOS / 'missing.json')
            self.assertEqual(cli.main(['optimize', '--scenario', missing, '--method', 'exact']), 1)
        with redirect_stdout(io.StringIO()), patch('sys.stderr', io.StringIO()):
            self.assertEqual(cli.main(['optimize', '--scenario', 'a.json', '--method', 'x']), 2)

    def test_cli_runs_both_real_optimizers_on_a_scenario(self) -> None:
        path = str(SCENARIOS / 'known_savings.json')
        for method in ('greedy', 'exact'):
            with self.subTest(method=method), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(['optimize', '--scenario', path, '--method', method]), 0)
                self.assertIn('Економія: 4.00 UAH', out.getvalue())
                self.assertIn('Енергія: 5.6000 → 5.6000 kWh', out.getvalue())


if __name__ == '__main__':
    unittest.main()
