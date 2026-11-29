import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from energyhome import dataio
from energyhome.dataio import (
    DataImporterError,
    _atomic_write_json,
    load_domain_json,
    load_scenario,
    save_results,
    save_schedule,
)
from energyhome.domain import (
    AllowedWindow,
    EnergyMeter,
    House,
    OptimizationResult,
    SavingsResult,
    Schedule,
    ScheduleConflictError,
    ScheduledRun,
)


class TestDataIOW6(unittest.TestCase):

    def test_fixtures_and_schedule_roundtrip(self) -> None:
        req = load_scenario(Path("config/scenarios/known_savings.json"))
        self.assertEqual(req.house.house_id, "house_known_savings")
        self.assertEqual(load_scenario(Path("config/scenarios/no_savings.json")).step_minutes, 15)
        self.assertEqual(
            load_scenario(Path("config/scenarios/impossible.json")).house.meter.max_power_kw, 4.0
        )

        device_ids = [d.device_id for d in req.house.devices]
        sched = Schedule([ScheduledRun("washer", req.period[0], 60)], device_ids=device_ids)
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "schedule.json"
            save_schedule(out_path, sched, timezone_name="Europe/Kyiv", device_ids=device_ids)
            raw = load_domain_json(out_path)
            self.assertEqual(raw["units"]["timezone"], "Europe/Kyiv")
            restored = Schedule.from_dict(raw)
            self.assertEqual(list(restored), list(sched))

    def test_missing_file_and_malformed_json(self) -> None:
        with self.assertRaises(DataImporterError):
            load_scenario(Path("config/scenarios/does_not_exist.json"))

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            for name, content in (("broken.json", "{broken"), ("list.json", "[1, 2]")):
                path = tmp / name
                path.write_text(content, encoding="utf-8")
                with self.assertRaises(DataImporterError):
                    load_scenario(path)
            binary = tmp / "binary.json"
            binary.write_bytes(b"\xff")
            with self.assertRaises(DataImporterError):
                load_scenario(binary)

    def test_loaded_window_limits_start_and_leaves_room_for_a_complete_cycle(self) -> None:
        request = load_scenario("config/scenarios/impossible.json")
        self.assertEqual(request.windows, {"heavy_boiler": AllowedWindow(0, 60)})
        start, _ = request.period
        last_allowed = ScheduledRun("heavy_boiler", start + timedelta(minutes=60), 120)
        schedule = Schedule([last_allowed], device_ids=["heavy_boiler"])
        with self.assertRaisesRegex(ScheduleConflictError, "power limit"):
            schedule.validate(request.house, request.windows, request.period, request.step_minutes)

        house = request.house
        meter = EnergyMeter(house.meter.meter_id, 6)
        request = replace(request, house=House(house.house_id, meter, house.devices))
        schedule.validate(request.house, request.windows, request.period, request.step_minutes)

        too_late = ScheduledRun("heavy_boiler", start + timedelta(minutes=120), 120)
        schedule = Schedule([too_late], device_ids=["heavy_boiler"])
        with self.assertRaisesRegex(ScheduleConflictError, "outside the allowed window"):
            schedule.validate(request.house, request.windows, request.period, request.step_minutes)

    def test_unknown_schema_version_and_root_fields(self) -> None:
        base = load_domain_json(Path("config/scenarios/no_savings.json"))
        missing = {k: v for k, v in base.items() if k != "period"}
        cases = [dict(base, schema_version=99), dict(base, schema_version=True),
                 missing, dict(base, extra_field=123)]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            for idx, payload in enumerate(cases):
                path = tmp / f"case_{idx}.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(DataImporterError):
                    load_scenario(path)

    def test_invalid_scenario_values(self) -> None:
        base = load_domain_json(Path("config/scenarios/no_savings.json"))
        cases = [
            dict(base, tariff_id="unknown"),
            dict(base, period=["2026-10-05T06:00:00+00:00", "2026-10-05T00:00:00+00:00"]),
            dict(base, step_minutes=0),
            dict(base, windows={"washer": {"earliest_minute": 60, "latest_minute": 0}}),
            dict(base, windows={"washer": {"earliest_minute": 0}}),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            for idx, payload in enumerate(cases):
                path = tmp / f"val_{idx}.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(DataImporterError):
                    load_scenario(path)

    def test_save_results_and_atomic_write_safety(self) -> None:
        req = load_scenario(Path("config/scenarios/known_savings.json"))
        sched = Schedule(
            [ScheduledRun("washer", req.period[0], 60)],
            device_ids=[d.device_id for d in req.house.devices],
        )
        original = tuple(sched)[0]
        moved = ScheduledRun("washer", original.start + timedelta(hours=11), 60)
        optimized = Schedule([moved], device_ids=["washer"])
        savings = SavingsResult(12.5, 8.5, 4.0, 32.0, 2.0, 2.0, ((original, moved),))
        res = OptimizationResult(optimized, savings, sched)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            res_path = tmp / "results.json"
            save_results(res_path, res, timezone_name="UTC")
            loaded = load_domain_json(res_path)
            self.assertEqual(Schedule.from_dict(loaded["baseline_schedule"]), sched)
            self.assertEqual(Schedule.from_dict(loaded["schedule"]), optimized)
            self.assertEqual(loaded["savings"]["savings_uah"], 4.0)
            self.assertEqual(loaded["savings"]["baseline_energy_kwh"], 2.0)
            self.assertEqual(loaded["savings"]["moved_runs"][0]["after"], moved.start.isoformat())
            self.assertEqual(loaded["units"]["currency"], "UAH")

            before_text = res_path.read_text(encoding="utf-8")
            with self.assertRaises(DataImporterError):
                _atomic_write_json(res_path, {"broken": object()})
            self.assertEqual(res_path.read_text(encoding="utf-8"), before_text)
            self.assertEqual(list(tmp.glob("*.tmp")), [])

    def test_concurrent_writes_use_distinct_temporary_paths(self) -> None:
        barrier = Barrier(2)
        replace_file = dataio.os.replace
        staged = []

        def simultaneous_replace(source: Path, target: Path) -> None:
            if source not in staged:
                staged.append(source)
                barrier.wait(timeout=5)
            replace_file(source, target)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "results.json"
            payloads = [{"revision": 1}, {"revision": 2}]
            with patch.object(dataio.os, "replace", simultaneous_replace):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertEqual(list(pool.map(lambda p: _atomic_write_json(target, p),
                                                   payloads)), [target, target])
            self.assertEqual(len(set(staged)), 2)
            self.assertIn(load_domain_json(target), payloads)
            self.assertEqual(list(Path(tmpdir).glob("*.tmp")), [])

    def test_retry_preserves_staged_json_on_windows_sharing_errors(self) -> None:
        replace_file = dataio.os.replace
        error = PermissionError("Destination temporarily locked")
        error.winerror = 5
        attempts = []

        def temporarily_locked(source: Path, target: Path) -> None:
            attempts.append(source)
            if len(attempts) == 1:
                raise error
            replace_file(source, target)

        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "results.json"
            with patch.object(dataio.os, "replace", temporarily_locked):
                _atomic_write_json(target, {"revision": 1})
            self.assertEqual(len(attempts), 2)
            self.assertEqual(attempts[0], attempts[1])
            self.assertEqual(load_domain_json(target), {"revision": 1})
            self.assertEqual(list(Path(tmpdir).glob("*.tmp")), [])
