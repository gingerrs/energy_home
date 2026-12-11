"""Verify final domain models and the JSON contracts shared across roles."""

import unittest
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from energyhome.dataio import (
    DataImporterError, load_domain_json, load_scenario, save_domain_json, save_schedule,
)
from energyhome.domain import (
    BatterySpec,
    CyclicDevice,
    EnergyMeter,
    FixedDevice,
    House,
    Schedule,
    ScheduledRun,
    SingleZoneTariff,
    SolarSystem,
    Tariff,
    TariffValidationError,
    ThermostaticDevice,
    ThreeZoneTariff,
    TwoZoneTariff,
    ValidationError,
    tariffs_from_dict,
    tariffs_to_dict,
)

CONFIG = Path(__file__).resolve().parents[1] / 'config'
SCENARIO = CONFIG / 'scenarios' / 'known_savings.json'


class TestDomainW8(unittest.TestCase):
    """Exercise compatibility and error handling with the shipped fixtures."""

    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def roundtrip_json(self, payload: dict[str, object]) -> dict[str, object]:
        """Write and reload a JSON object through the data I/O entry points."""
        return load_domain_json(save_domain_json(self.folder / 'copy.json', payload))

    def test_house_versions_preserve_all_components(self) -> None:
        expected = (FixedDevice, CyclicDevice, ThermostaticDevice)
        for filename, version in [('house.json', 1), ('house_battery.json', 2)]:
            with self.subTest(version=version):
                payload = load_domain_json(CONFIG / filename)
                house = House.from_dict(payload)
                restored = House.from_dict(self.roundtrip_json(house.to_dict()))
                self.assertEqual(tuple(map(type, restored.devices)), expected)
                self.assertEqual(restored.to_dict(), payload)
                if version == 1:
                    self.assertIsNone(restored.battery)
                    self.assertIsNone(restored.solar)
                else:
                    self.assertIsInstance(restored.battery, BatterySpec)
                    self.assertIsInstance(restored.solar, SolarSystem)
                    self.assertEqual(restored.battery.initial_soc_kwh, 5.0)
                    self.assertEqual(restored.solar.peak_kw, 4.2)

    def test_tariff_registry_roundtrip_preserves_rates_and_metadata(self) -> None:
        raw = load_domain_json(CONFIG / 'tariffs.json')
        original = tariffs_from_dict(raw)
        restored = tariffs_from_dict(self.roundtrip_json(tariffs_to_dict(original)))
        self.assertEqual(restored.schema, './tariffs.schema.json')
        self.assertIs(restored.synthetic, original.synthetic)
        self.assertEqual(tariffs_to_dict(restored), tariffs_to_dict(original))
        expected = {'single': SingleZoneTariff, 'two_zone': TwoZoneTariff,
                    'three_zone': ThreeZoneTariff}
        self.assertEqual({key: type(value) for key, value in restored.items()}, expected)
        start = datetime(2026, 10, 25, tzinfo=UTC)
        for tariff_id, tariff in restored.items():
            for hour in range(24):
                instant = start + timedelta(hours=hour)
                with self.subTest(tariff=tariff_id, instant=instant):
                    self.assertEqual(tariff.rate_at(instant), original[tariff_id].rate_at(instant))
                    self.assertEqual(tariff.zone_at(instant), original[tariff_id].zone_at(instant))

    def test_schedule_roundtrip_preserves_registry_and_absolute_start(self) -> None:
        request = load_scenario(SCENARIO)
        zone = timezone(timedelta(hours=2))
        start = request.period[0].astimezone(zone)
        plan = Schedule([ScheduledRun('washer', start, 60)], device_ids=['fridge', 'washer'])
        saved = save_schedule(self.folder / 'schedule.json', plan, timezone_name='Europe/Kyiv')
        export = load_domain_json(saved)
        restored = Schedule.from_dict(export)

        self.assertEqual(export['units'], {'duration': 'minutes', 'timezone': 'Europe/Kyiv'})
        self.assertEqual(restored.to_dict(), plan.to_dict())
        self.assertEqual(restored.to_dict()['device_ids'], ['fridge', 'washer'])
        self.assertIs(tuple(restored)[0].start.tzinfo, UTC)
        restored.validate(request.house, request.windows, request.period, request.step_minutes)

    def test_scenario_rejects_bad_grid_and_windows_during_load(self) -> None:
        scenario = load_domain_json(SCENARIO)
        bounds = {'earliest_minute': 0, 'latest_minute': 15}
        cases = (
            ('step does not divide horizon', {'step_minutes': 17}, 'whole number of steps'),
            ('fixed device', {'windows': {'fridge': bounds}}, 'Invalid allowed window'),
            ('unknown device', {'windows': {'absent': bounds}}, 'Invalid allowed window'),
        )
        for label, override, error in cases:
            with self.subTest(case=label), self.assertRaisesRegex(DataImporterError, error):
                path = save_domain_json(self.folder / 'scenario.json', scenario | override)
                load_scenario(path)

    def test_scenario_rejects_unknown_nested_schema_and_type(self) -> None:
        scenario = load_domain_json(SCENARIO)
        original = load_domain_json(CONFIG / 'house_battery.json')
        cases = {
            'house version': original | {'schema_version': 3},
            'battery version': original | {'battery': original['battery'] | {'schema_version': 2}},
            'device type': original | {'devices': [original['devices'][0] | {'type': 'unknown'}]},
        }
        for label, house in cases.items():
            with self.subTest(case=label), self.assertRaises(DataImporterError):
                path = save_domain_json(self.folder / 'scenario.json', scenario | {'house': house})
                load_scenario(path)

    def test_house_rejects_invalid_components_before_serialization(self) -> None:
        meter = EnergyMeter('meter', 10.0)
        cases = (
            ({'meter': None}, 'EnergyMeter'),
            ({'devices': [meter]}, 'Device values'),
            ({'devices': 0}, 'Device values'),
            ({'battery': SolarSystem('pv', 3.0)}, 'BatterySpec'),
            ({'solar': {}}, 'SolarSystem'),
        )
        for parameters, error in cases:
            with self.subTest(parameters=parameters):
                with self.assertRaisesRegex(ValidationError, error):
                    House('home', **({'meter': meter} | parameters))

    def test_scenario_reports_unrepresentable_battery_capacity(self) -> None:
        scenario = load_domain_json(SCENARIO)
        house = load_domain_json(CONFIG / 'house_battery.json')
        house['battery']['capacity_kwh'] = 10 ** 400
        path = save_domain_json(self.folder / 'scenario.json', scenario | {'house': house})
        with self.assertRaisesRegex(DataImporterError, 'capacity_kwh.*finite'):
            load_scenario(path)

    def test_custom_tariff_reports_unsupported_json_export(self) -> None:
        class CustomTariff(Tariff):
            def rate_at(self, timestamp: datetime) -> float:
                return 2.50

            def zone_at(self, timestamp: datetime) -> str:
                return 'custom'

        tariff = CustomTariff('custom', 'Custom', 'UTC')
        self.assertEqual(tariff.rate_at(datetime(2026, 1, 1, tzinfo=UTC)), 2.50)
        with self.assertRaisesRegex(TariffValidationError, 'no JSON representation'):
            tariffs_to_dict({'custom': tariff})
