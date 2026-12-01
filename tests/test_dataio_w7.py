import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import fsum, isfinite
from pathlib import Path
from sys import float_info
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from energyhome.dataio import (
    DataImporterError, SourceConfig, export_csv, generate_consumption_scenario,
    iter_meter_csv, load_demo_profile, load_domain_json, save_domain_json,
)


FIXTURES = Path(__file__).resolve().parents[1] / 'data' / 'demo' / 'w7'


class ConsumptionScenarioTests(unittest.TestCase):
    def test_seed_only_changes_noise(self) -> None:
        first = generate_consumption_scenario(seed=42)
        repeated = generate_consumption_scenario(seed=42)
        changed = generate_consumption_scenario(seed=43)
        self.assertEqual(list(first.total), list(repeated.total))
        self.assertEqual(first.manifest, repeated.manifest)
        self.assertNotEqual(first.total.power_kw, changed.total.power_kw)
        for key, profile in first.components.items():
            self.assertEqual(list(profile), list(repeated.components[key]))
            self.assertEqual(list(profile), list(changed.components[key]))

    def test_full_cycles_add_up_before_noise(self) -> None:
        for step in (15, 60):
            with self.subTest(step=step):
                data = generate_consumption_scenario(days=2, step_minutes=step, noise_kw=0)
                expected = {'base': 9.6, 'router': 4.8, 'washer': 6.0, 'boiler': 24.0}
                self.assertEqual(set(data.components), set(expected))
                for key, energy in expected.items():
                    self.assertAlmostEqual(data.components[key].energy_kwh(), energy)
                clean = [fsum(points) for points in zip(
                    *(profile.power_kw for profile in data.components.values()))]
                self.assertEqual(data.total.power_kw, clean)
                self.assertAlmostEqual(data.total.energy_kwh(), 44.4)

        clean = generate_consumption_scenario('low-load', noise_kw=0)
        noisy = generate_consumption_scenario('low-load', seed=42, noise_kw=0.5)
        for before, after in zip(clean.total.power_kw, noisy.total.power_kw, strict=True):
            self.assertGreaterEqual(after, 0)
            self.assertLessEqual(abs(after - before), 0.5 + 1e-12)
        self.assertIn(0.0, noisy.total.power_kw)

    def test_export_round_trip_preserves_utc_grid_powers_and_label(self) -> None:
        start = datetime(2026, 10, 25, tzinfo=ZoneInfo('Europe/Kyiv'))
        scenario = generate_consumption_scenario('peak', start=start, step_minutes=30)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            csv_path = export_csv(root / 'peak.csv', scenario)
            manifest_path = save_domain_json(csv_path.with_suffix('.quality.json'), scenario.manifest)
            manifest = load_domain_json(manifest_path)
            self.assertEqual(manifest, scenario.manifest)
            self.assertEqual(manifest['label'], 'peak')
            self.assertEqual(manifest['timezone'], 'UTC')
            self.assertEqual(manifest['power_unit'], 'kW')
            for name, profile in {'power': scenario.total, **scenario.components}.items():
                cfg = SourceConfig(step_minutes=30, power_column=f'{name}_kw')
                self.assertEqual(list(load_demo_profile(csv_path, cfg)), list(profile))
            self.assertEqual(scenario.total.start_time(), start.astimezone(UTC))
            self.assertEqual(scenario.total.end_time() - scenario.total.start_time(),
                             timedelta(days=1))

    def test_invalid_generator_parameters(self) -> None:
        for options in (
            {'label': 'unknown'}, {'label': []}, {'seed': True}, {'days': 0}, {'step_minutes': 7},
            {'start': datetime(2026, 1, 15)}, {'noise_kw': -1}, {'noise_kw': float('inf')},
            {'start': datetime.max.replace(tzinfo=UTC)}, {'days': 10 ** 20},
            {'noise_kw': 10 ** 1000},
        ):
            with self.subTest(options=options), self.assertRaises(DataImporterError):
                generate_consumption_scenario(**options)

    def test_large_finite_noise_stays_finite(self) -> None:
        data = generate_consumption_scenario(noise_kw=float_info.max)
        self.assertTrue(all(isfinite(power) and power >= 0 for power in data.total.power_kw))

    def test_failed_export_preserves_original_file(self) -> None:
        scenario = generate_consumption_scenario()
        with TemporaryDirectory() as directory:
            path = export_csv(Path(directory) / 'normal.csv', scenario)
            saved = path.read_bytes()
            washer = scenario.components['washer']
            stamp = washer.timestamps[0]
            washer.timestamps[0] += timedelta(minutes=15)
            with self.assertRaisesRegex(DataImporterError, 'timestamp grid'):
                export_csv(path, scenario)
            washer.timestamps[0] = stamp
            washer.power_kw.pop()
            with self.assertRaises(DataImporterError):
                export_csv(path, scenario)
            self.assertEqual(path.read_bytes(), saved)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_export_rejects_component_name_reserved_for_total(self) -> None:
        scenario = generate_consumption_scenario()
        invalid = replace(scenario, components={'power': scenario.components['router']})
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'normal.csv'
            with self.assertRaisesRegex(DataImporterError, 'column names must be unique'):
                export_csv(path, invalid)
            self.assertFalse(path.exists())

    def test_shared_fixtures_replay_from_manifest(self) -> None:
        for name, count in (('normal', 96), ('peak', 96), ('low-load', 96),
                            ('empty', 0), ('historical-hourly', 192)):
            with self.subTest(name=name), TemporaryDirectory() as directory:
                manifest = load_domain_json(FIXTURES / f'{name}.quality.json')
                params = manifest['generation_params']
                data = generate_consumption_scenario(
                    manifest['label'], seed=manifest['seed'], days=params['days'],
                    step_minutes=manifest['step_minutes'], noise_kw=params['noise_kw'],
                    start=datetime.fromisoformat(manifest['period'][0]),
                )
                self.assertEqual(manifest, data.manifest)
                fixture = FIXTURES / f'{name}.csv'
                recreated = export_csv(Path(directory) / fixture.name, data)
                self.assertEqual(fixture.read_text(), recreated.read_text())
                cfg = SourceConfig(step_minutes=manifest['step_minutes'])
                self.assertEqual(len(list(iter_meter_csv(fixture, cfg))), count)
                if name == 'empty':
                    self.assertIsNone(load_demo_profile(fixture, cfg))
                    self.assertEqual(manifest['period'][0], manifest['period'][1])
                    self.assertEqual(params['days'], 0)

        peaks = [generate_consumption_scenario(name).total.peak_kw()
                 for name in ('low-load', 'normal', 'peak')]
        self.assertEqual(peaks, sorted(set(peaks)))

    def test_solar_and_historical_load_share_a_grid(self) -> None:
        manifest = load_domain_json(FIXTURES / 'solar-hourly.quality.json')
        solar_cfg = SourceConfig(step_minutes=60, power_column=manifest['power_column'])
        solar = load_demo_profile(FIXTURES / 'solar-hourly.csv', solar_cfg)
        history = load_demo_profile(
            FIXTURES / 'historical-hourly.csv', SourceConfig(step_minutes=60),
        )
        self.assertEqual(manifest['source'], 'synthetic')
        self.assertEqual(solar.timestamps, history.timestamps[:24])
        self.assertEqual(solar.power_kw[0], 0)
        self.assertGreater(solar.power_kw[12], history.power_kw[12])
