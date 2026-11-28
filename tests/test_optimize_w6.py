"""W6-E: optimization controller and CLI with stand-in W6-B/W6-C functions."""

import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import SimpleQueue
from unittest.mock import patch

from energyhome import cli, core, ui
from energyhome.domain import (
    CyclicDevice, EnergyMeter, FixedDevice, House, OptimizationRequest, OptimizationResult,
    SavingsResult, Schedule, ScheduleConflictError, ScheduledRun, tariff_from_config,
)

ROOT = Path(__file__).resolve().parents[1]
START = datetime(2026, 1, 15, tzinfo=timezone.utc)


def small_request() -> OptimizationRequest:
    """A washer that starts at 01:00 for 90 minutes next to a fixed base load."""
    registry = json.loads((ROOT / 'config/tariffs.json').read_text(encoding='utf-8'))['tariffs']
    house = House('demo', EnergyMeter('meter', 5.0),
                  [FixedDevice('router', 0.05), CyclicDevice('washer', 1.8, 90, 60)])
    return OptimizationRequest(house, tariff_from_config('two_zone', registry),
                               (START, START + timedelta(days=1)), 15)


class TestOptimizationController(unittest.TestCase):
    def setUp(self) -> None:
        self.requests: list[tuple[str, OptimizationRequest]] = []
        self.results: SimpleQueue[tuple[str, str]] = SimpleQueue()

    def optimizer(self, name: str, hour: int):
        def optimize(request: OptimizationRequest) -> OptimizationResult:
            self.requests.append((name, request))
            run = ScheduledRun('washer', START + timedelta(hours=hour), 90)
            return OptimizationResult(Schedule([run], device_ids=['router', 'washer']),
                                      SavingsResult(4.05, 2.03, 2.02, 49.88))
        return optimize

    def run_ui(self, method: str = 'greedy', limit: str = '', scenario: str = 'small.json',
            **injected: object) -> tuple[str, str]:
        injected.setdefault('load', lambda _path: small_request())
        injected.setdefault('optimizers', {'greedy': self.optimizer('greedy', 22),
                                           'exact': self.optimizer('exact', 23)})
        ui._run_optimization(self.results, scenario, method, limit, **injected)
        return self.results.get_nowait()

    def test_controller_passes_limit_and_shows_both_schedules(self) -> None:
        status, text = self.run_ui(limit='3.5')
        self.assertEqual(status, 'Оптимізацію завершено')
        name, request = self.requests[0]
        self.assertEqual((name, request.house.meter.max_power_kw), ('greedy', 3.5))
        self.assertEqual([d.device_id for d in request.house.devices], ['router', 'washer'])
        self.assertIn('Початковий розклад:\n  washer: 2026-01-15T01:00:00+00:00 (90 хв)', text)
        self.assertIn('Новий розклад:\n  washer: 2026-01-15T22:00:00+00:00 (90 хв)', text)
        self.assertIn('savings_uah: 2.02', text)

    def test_method_choice_changes_the_call(self) -> None:
        self.run_ui('greedy')
        status, text = self.run_ui('exact')
        self.assertEqual([name for name, _ in self.requests], ['greedy', 'exact'])
        self.assertIn('Метод: exact', text)
        self.assertIn('23:00:00', text)

    def test_infeasible_and_search_limit_states_hide_the_table(self) -> None:
        def infeasible(_request: OptimizationRequest) -> OptimizationResult:
            raise ScheduleConflictError('washer exceeds the 5.0 kW limit at 22:00')

        status, text = self.run_ui(optimizers={'greedy': infeasible})
        self.assertEqual(status, 'Неможливий розклад')
        self.assertIn('washer exceeds', text)
        self.assertNotIn('Новий розклад', text)

        class SearchLimitError(cli.EnergyError):
            pass

        def too_big(_request: OptimizationRequest) -> OptimizationResult:
            raise SearchLimitError('120000 combinations > 10000')

        with patch.object(core, 'SearchLimitError', SearchLimitError, create=True):
            status, _ = self.run_ui('exact', optimizers={'exact': too_big})
        self.assertEqual(status, 'Перевищено межу перебору exact')
        self.assertEqual(self.run_ui(limit='abc')[0], 'Помилка')
        self.assertEqual(self.run_ui(scenario='')[1], 'Виберіть файл сценарію (JSON).')


class TestOptimizeCommand(unittest.TestCase):
    def test_cli_exit_codes(self) -> None:
        fake = lambda *_args, **_kwargs: 'Новий розклад:'  # noqa: E731
        with patch.object(cli, 'optimize_scenario', fake), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['optimize', '--scenario', 'small.json']), 0)
        self.assertIn('Новий розклад', out.getvalue())
        with self.assertLogs('energyhome.cli', 'ERROR') as logs:
            self.assertEqual(cli.main(['optimize', '--scenario', 'missing.json',
                                       '--method', 'exact']), 1)
        self.assertIn('core.optimize_exact_small', logs.output[0])
        with redirect_stdout(io.StringIO()), patch('sys.stderr', io.StringIO()):
            self.assertEqual(cli.main(['optimize', '--scenario', 'a.json', '--method', 'x']), 2)


if __name__ == '__main__':
    unittest.main()
