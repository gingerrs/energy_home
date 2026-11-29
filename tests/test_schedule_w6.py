"""Verify the domain rules shared by the schedule optimizers."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from energyhome.domain import (
    AllowedWindow,
    CyclicDevice,
    EnergyMeter,
    FixedDevice,
    House,
    OptimizationRequest,
    SavingsResult,
    Schedule,
    ScheduleConflictError,
    ScheduledRun,
    SingleZoneTariff,
    ThermostaticDevice,
    ValidationError,
)


class TestScheduleConstraints(unittest.TestCase):
    def setUp(self) -> None:
        self.start = datetime(2026, 10, 5, 12, tzinfo=UTC)
        self.period = (self.start, self.start + timedelta(hours=1))
        self.washer = CyclicDevice('washer', 2.0, 30, 0)
        self.dryer = CyclicDevice('dryer', 1.5, 30, 30)
        self.base = FixedDevice('fridge', 0.5)
        self.house = House('home', EnergyMeter('meter', 2.5),
                           [self.washer, self.dryer, self.base])
        self.windows = {'washer': AllowedWindow(0, 15), 'dryer': AllowedWindow(30, 30)}

    def run_at(self, device_id: str, minute: int, duration: int = 30) -> ScheduledRun:
        return ScheduledRun(device_id, self.start + timedelta(minutes=minute), duration)

    def schedule(self, *runs: ScheduledRun) -> Schedule:
        return Schedule(runs, device_ids=(device.device_id for device in self.house.devices))

    def test_accepts_complete_cycles_on_grid_and_preserves_energy(self) -> None:
        before = self.schedule(self.run_at('washer', 0), self.run_at('dryer', 30))
        after = self.schedule(self.run_at('washer', 15), self.run_at('dryer', 45))
        longer_period = (self.start, self.start + timedelta(minutes=75))
        later_window = dict(self.windows, dryer=AllowedWindow(30, 45))
        for schedule in (before, after):
            with self.subTest(schedule=list(schedule)):
                restored = Schedule.from_dict(schedule.to_dict())
                restored.validate(self.house, later_window, longer_period, 15)
                self.assertEqual(list(restored), list(schedule))
        power = {device.device_id: device.power_kw for device in self.house.devices}
        before_energy, after_energy = (sum(power[r.device_id] * r.duration / 60 for r in plan)
                                       for plan in (before, after))
        self.assertEqual((before_energy, after_energy), (1.75, 1.75))

    def test_rejects_window_grid_duration_and_horizon_violations(self) -> None:
        cases = [(self.run_at('washer', 30), 'allowed window'),
                 (self.run_at('washer', 1), 'interval grid'),
                 (self.run_at('washer', 15, 15), 'duration changed'),
                 (self.run_at('washer', 45), 'outside the horizon'),
                 (self.run_at('washer', -15), 'outside the horizon')]
        for run, message in cases:
            with self.subTest(run=run), self.assertRaises(ScheduleConflictError) as raised:
                self.schedule(run).validate(self.house, self.windows, self.period, 15,
                                            require_all=False)
            self.assertIsInstance(raised.exception, ValidationError)
            self.assertIn(message, str(raised.exception))
            self.assertIn(run.device_id, str(raised.exception))
            self.assertIn(run.start.isoformat(), str(raised.exception))

    def test_rejects_duplicate_missing_and_nonschedulable_devices(self) -> None:
        washer = self.run_at('washer', 0)
        cases = [(self.schedule(washer, self.run_at('washer', 15)), 'repeated cycle.*washer'),
                 (self.schedule(washer, self.run_at('washer', 30)), 'repeated cycle.*washer'),
                 (self.schedule(washer), 'Missing cycles.*dryer'),
                 (self.schedule(self.run_at('fridge', 0)), 'Unexpected.*fridge'),
                 (Schedule([self.run_at('other', 0)], device_ids=['other']), 'Unexpected.*other')]
        for schedule, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValidationError, message):
                schedule.validate(self.house, self.windows, self.period, 15)

    def test_counts_concurrent_cycles_and_fixed_base_toward_limit(self) -> None:
        runs = self.schedule(self.run_at('washer', 15), self.run_at('dryer', 30))
        house = House('home', EnergyMeter('meter', 3.5), self.house.devices)
        with self.assertRaises(ScheduleConflictError) as raised:
            runs.validate(house, self.windows, self.period, 15)
        message = str(raised.exception)
        for value in ('washer', 'dryer', 'fridge', '2026-10-05 12:30:00+00:00'):
            self.assertIn(value, message)

        house = House('home', EnergyMeter('meter', 0.4), [self.base])
        with self.assertRaisesRegex(ScheduleConflictError, 'power limit.*fridge'):
            Schedule().validate(house, {}, self.period, 15)

    def test_counts_thermostatic_load_between_schedule_grid_points(self) -> None:
        pump = ThermostaticDevice('pump', 1.0, 0.1, cycle_minutes=7)
        house = House('home', EnergyMeter('meter', 2.5), [self.washer, pump])
        runs = self.schedule(self.run_at('washer', 15))
        with self.assertRaisesRegex(ScheduleConflictError, '12:21:00.*pump.*washer'):
            runs.validate(house, {'washer': self.windows['washer']}, self.period, 15)

    def test_rejects_bad_horizon_steps_and_windows(self) -> None:
        washer = self.schedule(self.run_at('washer', 0))
        cases = [({}, (self.start, self.start), 15),
                 ({}, (self.start, self.start + timedelta(minutes=59)), 15),
                 ({}, (self.start.replace(tzinfo=None), self.period[1]), 15),
                 ({}, self.period, True),
                 ({'fridge': AllowedWindow(0, 0)}, self.period, 15),
                 ({'washer': (0, 15)}, self.period, 15)]
        for windows, period, step in cases:
            with self.subTest(windows=windows, period=period, step=step):
                with self.assertRaises(ValidationError):
                    washer.validate(self.house, windows, period, step, require_all=False)
        for bounds in [(-1, 0), (15, 0), (False, 15)]:
            with self.subTest(bounds=bounds), self.assertRaises(ValidationError):
                AllowedWindow(*bounds)

    def test_uses_elapsed_time_on_a_dst_boundary(self) -> None:
        kyiv = ZoneInfo('Europe/Kyiv')
        period = (datetime(2026, 3, 29, 2, 30, tzinfo=kyiv),
                  datetime(2026, 3, 29, 5, 30, tzinfo=kyiv))
        house = House('home', EnergyMeter('meter', 2.5), [self.washer])
        start = datetime(2026, 3, 29, 4, 45, tzinfo=kyiv)
        run = ScheduledRun('washer', start, 30)
        self.schedule(run).validate(house, {'washer': AllowedWindow(75, 75)}, period, 15)

    def test_supports_partial_candidates_and_exact_limit(self) -> None:
        fridge = FixedDevice('fridge', 0.1)
        washer = CyclicDevice('washer', 0.2, 30)
        house = House('home', EnergyMeter('meter', 0.3), [washer, self.dryer, fridge])
        schedule = self.schedule(self.run_at('washer', 0))
        schedule.validate(house, self.windows, self.period, 15, require_all=False)

    def test_request_keeps_a_read_only_copy_of_windows(self) -> None:
        tariff = SingleZoneTariff('single', 'Flat', 'UTC', 3.0)
        windows = {'washer': AllowedWindow(0, 0)}
        request = OptimizationRequest(self.house, tariff, self.period, 15, windows=windows)
        before_hash = hash(request)

        windows.clear()
        self.assertEqual(request.windows, {'washer': AllowedWindow(0, 0)})
        with self.assertRaises(TypeError):
            request.windows['washer'] = AllowedWindow(0, 15)
        with self.assertRaisesRegex(ScheduleConflictError, 'outside the allowed window'):
            self.schedule(self.run_at('washer', 15)).validate(
                request.house, request.windows, request.period, request.step_minutes,
                require_all=False,
            )
        self.assertEqual(hash(request), before_hash)
        self.assertEqual(hash(OptimizationRequest(self.house, tariff, self.period, 15)), before_hash)
        self.assertEqual(replace(request, step_minutes=30).windows, request.windows)
        self.assertNotEqual(replace(request, windows={}), request)

    def test_request_and_savings_preserve_the_previous_constructor_contract(self) -> None:
        tariff = SingleZoneTariff('single', 'Flat', 'UTC', 3.0)
        request = OptimizationRequest(self.house, tariff, self.period, 15, self.windows)
        self.assertEqual(request.windows['washer'], AllowedWindow(0, 15))
        self.assertEqual(OptimizationRequest(self.house, tariff, self.period).windows, {})
        self.assertIsNone(SavingsResult(6.0, 4.0, 2.0, 100 / 3).baseline_energy_kwh)
        moves = ((self.run_at('washer', 0), self.run_at('washer', 15)),)
        savings = SavingsResult(6.0, 4.0, 2.0, 100 / 3, 1.75, 1.75, moves)
        self.assertEqual(savings.baseline_energy_kwh, savings.optimized_energy_kwh)
        self.assertEqual(savings.moved_runs, moves)
