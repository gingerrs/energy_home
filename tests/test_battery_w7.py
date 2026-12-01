"""W7-A: BatterySpec, optional SolarSystem, EnergyFlows and versioned house JSON."""

import json
import unittest
from pathlib import Path

from energyhome.domain import (
    BatterySpec, EnergyFlows, EnergyMeter, House, SolarSystem, ValidationError,
)

HOUSE_V1 = Path(__file__).resolve().parents[1] / 'config' / 'house.json'


def battery(**changes: object) -> BatterySpec:
    """10 kWh battery at half charge; `changes` override single fields."""
    values = dict(capacity_kwh=10, initial_soc_kwh=5, charge_kw=3, discharge_kw=2.5,
                  eta_charge=0.95, eta_discharge=0.9)
    return BatterySpec(**{**values, **changes})


class TestBatteryW7(unittest.TestCase):
    def test_round_trip_keeps_every_field(self) -> None:
        spec = battery()
        data = json.loads(json.dumps(spec.to_dict()))
        self.assertEqual(data, {'schema_version': 1, 'type': 'battery', 'capacity_kwh': 10.0,
                                'initial_soc_kwh': 5.0, 'charge_kw': 3.0, 'discharge_kw': 2.5,
                                'eta_charge': 0.95, 'eta_discharge': 0.9})
        self.assertEqual(BatterySpec.from_dict(data), spec)
        house = House('h1', EnergyMeter('m1', 5.0), battery=spec,
                      solar=SolarSystem('roof', 4.2))
        data = json.loads(json.dumps(house.to_dict()))
        self.assertEqual(data['schema_version'], 2)
        again = House.from_dict(data)
        self.assertEqual((again.battery, again.solar), (spec, SolarSystem('roof', 4.2)))
        self.assertEqual(again.to_dict(), data)

    def test_invalid_soc_efficiency_capacity_and_power(self) -> None:
        for change in ({'initial_soc_kwh': -0.1}, {'initial_soc_kwh': 10.01},
                       {'eta_charge': 0}, {'eta_discharge': 1.01}, {'eta_charge': -0.5},
                       {'capacity_kwh': 0}, {'capacity_kwh': -1}, {'charge_kw': 0},
                       {'discharge_kw': -2}, {'charge_kw': True},
                       {'capacity_kwh': float('nan')}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                battery(**change)
        # Closed bounds are valid: empty, full and lossless.
        self.assertEqual(battery(initial_soc_kwh=0).initial_soc_kwh, 0.0)
        self.assertEqual(battery(initial_soc_kwh=10, eta_charge=1).eta_charge, 1.0)
        for bad in ({**battery().to_dict(), 'extra': 1}, {**battery().to_dict(), 'type': 'x'},
                    {k: v for k, v in battery().to_dict().items() if k != 'eta_charge'}):
            with self.subTest(data=bad), self.assertRaises(ValidationError):
                BatterySpec.from_dict(bad)
        with self.assertRaises(ValidationError):
            SolarSystem('roof', 0)

    def test_flows_stay_separate_and_balance(self) -> None:
        # Sunny hour: 2 kWh generated, 3 kWh used, 0.5 kWh charged, 1.5 kWh imported.
        flows = EnergyFlows(load_kwh=3, generation_kwh=2, grid_import_kwh=1.5,
                            battery_charge_kwh=0.5)
        self.assertEqual((flows.load_kwh, flows.grid_export_kwh), (3, 0.0))
        with self.assertRaises(ValidationError):  # export hidden as negative load
            EnergyFlows(load_kwh=-1, generation_kwh=0)
        with self.assertRaises(ValidationError):  # 1 kWh disappears
            EnergyFlows(load_kwh=3, generation_kwh=2, grid_import_kwh=2)

    def test_old_house_json_reads_by_explicit_version(self) -> None:
        data = json.loads(HOUSE_V1.read_text(encoding='utf-8'))
        house = House.from_dict(data)
        self.assertEqual((house.battery, house.solar), (None, None))
        self.assertEqual(house.to_dict(), data)
        example = json.loads((HOUSE_V1.parent / 'house_battery.json').read_text(encoding='utf-8'))
        self.assertEqual(House.from_dict(example).battery, battery())
        for bad in ({**data, 'battery': battery().to_dict()}, {**data, 'schema_version': 2},
                    {**data, 'schema_version': 3}):
            with self.subTest(version=bad['schema_version']), self.assertRaises(ValidationError):
                House.from_dict(bad)


if __name__ == '__main__':
    unittest.main()
