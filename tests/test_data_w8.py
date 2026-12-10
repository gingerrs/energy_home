"""W8-B: reproducible demo data, manifest totals and regressions after all integrations."""

import gzip
import json
import tempfile
import unittest
import zipfile
from dataclasses import asdict
from pathlib import Path

from energyhome.dataio import (
    DataImporterError, QualityReport, SourceConfig, export_csv, generate_consumption_scenario,
    iter_clean_readings, iter_meter_csv, load_demo_profile, load_domain_json, load_scenario,
    resample_readings, save_domain_json,
)
from energyhome.domain import tariffs_to_dict
from scripts.prepare_data import MANIFEST, file_entry, regenerate_fixtures, verify

ROOT = Path(__file__).resolve().parents[1]
NORMAL = ROOT / 'data' / 'demo' / 'w7' / 'normal.csv'


class TestDataW8(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_clean_preparation_gives_manifest_and_control_totals(self) -> None:
        self.assertEqual(regenerate_fixtures(self.tmp / 'w7'), [])
        self.assertEqual(verify(json.loads(MANIFEST.read_text(encoding='utf-8'))), [])
        files = json.loads(MANIFEST.read_text(encoding='utf-8'))['files']
        self.assertEqual(files['data/demo/meter_15min.csv']['energy_kwh'], '1.0')
        normal = files['data/demo/w7/normal.csv']
        self.assertEqual((normal['rows'], normal['first'], normal['last']),
                         (96, '2026-01-15T00:00:00+00:00', '2026-01-15T23:45:00+00:00'))
        self.assertAlmostEqual(float(normal['energy_kwh']), 22.2, delta=0.05)
        self.assertEqual(files['data/generated/synthetic_2008.csv']['energy_kwh'], '7136.7368225')

    def test_export_import_keeps_fields_also_compressed(self) -> None:
        scenario = generate_consumption_scenario('normal', seed=42)
        csv_path = export_csv(self.tmp / 'normal.csv', scenario)
        meta = load_domain_json(save_domain_json(self.tmp / 'normal.quality.json',
                                                 scenario.manifest))
        self.assertEqual(meta, scenario.manifest)
        self.assertEqual(file_entry(csv_path), file_entry(NORMAL))
        config = SourceConfig(step_minutes=meta['step_minutes'])
        profile = load_demo_profile(csv_path, config)
        self.assertEqual((profile.timestamps, profile.power_kw),
                         (scenario.total.timestamps, scenario.total.power_kw))
        washer = load_demo_profile(csv_path, SourceConfig(step_minutes=15,
                                                          power_column='washer_kw'))
        self.assertEqual(washer.power_kw, scenario.components['washer'].power_kw)
        gz_path = self.tmp / 'normal.csv.gz'
        gz_path.write_bytes(gzip.compress(csv_path.read_bytes()))
        with zipfile.ZipFile(self.tmp / 'normal.zip', 'w') as archive:
            archive.write(csv_path, 'normal.csv')
        plain = list(iter_meter_csv(csv_path, config))
        self.assertEqual(list(iter_meter_csv(gz_path, config)), plain)
        self.assertEqual(list(iter_meter_csv(self.tmp / 'normal.zip', config)), plain)

    def test_battery_solar_scenario_json_roundtrip(self) -> None:
        payload = load_domain_json(ROOT / 'config/scenarios/known_savings.json')
        house = load_domain_json(ROOT / 'config/house_battery.json')
        payload['house'] = house
        request = load_scenario(save_domain_json(self.tmp / 'scenario.json', payload))
        self.assertEqual(request.house.to_dict(), house)

        payload.update(
            house=request.house.to_dict(),
            tariffs=tariffs_to_dict({request.tariff.tariff_id: request.tariff}),
            period=[moment.isoformat() for moment in request.period],
            step_minutes=request.step_minutes,
            windows={device_id: asdict(window) for device_id, window in request.windows.items()},
        )
        restored = load_scenario(save_domain_json(self.tmp / 'restored.json', payload))
        self.assertEqual(restored.house.to_dict(), house)
        self.assertEqual(restored.tariff.to_dict(), request.tariff.to_dict())
        self.assertEqual(restored.period, request.period)
        self.assertEqual(restored.step_minutes, request.step_minutes)
        self.assertEqual(restored.windows, request.windows)

    def test_verify_reports_invalid_quality_step(self) -> None:
        csv_path = self.tmp / 'meter.csv'
        csv_path.write_bytes(NORMAL.read_bytes())
        manifest = {'files': {csv_path.name: file_entry(csv_path)}}
        quality = csv_path.with_suffix('.quality.json')
        for payload in ({}, {'step_minutes': True}, {'step_minutes': 0}):
            with self.subTest(payload=payload):
                save_domain_json(quality, payload)
                problems = verify(manifest, self.tmp)
                self.assertEqual(len(problems), 1)
                self.assertIn(quality.name, problems[0])
                self.assertIn('step_minutes', problems[0])

    def test_boundary_chunk_partial_bucket_and_malformed_source(self) -> None:
        config = SourceConfig(step_minutes=15)
        runs = [list(iter_clean_readings(NORMAL, QualityReport(), config, size))
                for size in (1, 17, 95, 96, 1000)]
        self.assertTrue(all(run == runs[0] for run in runs))
        # 5 quarter-hours: one complete hour plus a partial bucket with the same energy.
        buckets = list(resample_readings(runs[0][:5], 15, 60))
        self.assertEqual([(b.samples, b.complete) for b in buckets], [(4, True), (1, False)])
        self.assertAlmostEqual(sum(b.energy_kwh for b in buckets),
                               sum(r.power_kw for r in runs[0][:5]) / 4)
        broken = self.tmp / 'broken.csv'
        broken.write_text(NORMAL.read_text(encoding='utf-8') + '2026-01-16T00:00:00+00:00,abc\n',
                          encoding='utf-8', newline='\n')
        with self.assertRaisesRegex(DataImporterError, '98'):
            list(iter_meter_csv(broken, config))
        manifest = {'files': {'broken.csv': file_entry(NORMAL)}}
        self.assertEqual(file_entry(broken)['energy_kwh'], 'malformed')
        self.assertEqual(len(verify(manifest, self.tmp)), 1)


if __name__ == '__main__':
    unittest.main()
