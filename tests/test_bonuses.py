"""Regression checks for the demo's three bonus workflows."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from energyhome.analytics import forecast_next_day, plot_optimized_profile
from energyhome.bonuses import MeterSelection, forecast_report, solar_report, tariff_report
from energyhome.cli import load_tariffs, optimization_report, with_power_limit
from energyhome.core import DispatchPolicy, compare_meter_tariffs, simulate_battery
from energyhome.dataio import (
    SolarScenario, load_domain_json, load_scenario, load_scenario_document, save_domain_json,
    save_scenario,
)
from energyhome.domain import (
    EnergyError, House, LoadProfile, MeterReading, SingleZoneTariff, ValidationError,
)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data' / 'demo'
HOURLY = DATA / 'w7' / 'historical-hourly.csv'
SOLAR = DATA / 'w7' / 'solar-hourly.csv'
HOUSE = ROOT / 'config' / 'house_battery.json'
TARIFFS = ROOT / 'config' / 'tariffs.json'
SCENARIO = ROOT / 'config' / 'scenarios' / 'known_savings.json'


class TestBonuses(TestCase):
    def test_three_tariffs_use_the_same_period_and_observations(self) -> None:
        text = tariff_report(MeterSelection(DATA / 'meter_15min.csv', TARIFFS)).text
        for expected in ('1.0000 kWh', 'single: 2.50', 'two_zone: 1.25', 'three_zone: 1.00',
                         'Найдешевший тариф: three_zone'):
            self.assertIn(expected, text)
        start = datetime(2026, 1, 15, tzinfo=UTC)
        tariffs = load_tariffs(TARIFFS)
        readings = [MeterReading(start, 1), MeterReading(start + timedelta(minutes=30), 2)]
        results = compare_meter_tariffs(readings, 15, tariffs.values())
        self.assertEqual(results['single'].energy_kwh, 0.75)
        self.assertEqual(results['three_zone'].total_cost, 0.75)
        with self.assertRaisesRegex(EnergyError, 'No data'):
            compare_meter_tariffs([], 15, tariffs.values())

    def test_tariff_ties_name_all_winners(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'zero.csv'
            path.write_text('timestamp,power_kw\n2026-01-15T00:00:00+00:00,0\n',
                            encoding='utf-8')
            result = tariff_report(MeterSelection(path, TARIFFS))
        self.assertIn('Однакова мінімальна вартість: single, two_zone, three_zone', result.text)

    def test_solar_sale_uses_only_exported_energy(self) -> None:
        source = MeterSelection(HOURLY, TARIFFS)
        policy = DispatchPolicy(1.25, 2.50)
        result = solar_report(source, SOLAR, 'two_zone', 1, HOUSE, policy).text
        for expected in ('2026-01-16 00:00', '9.3530 kWh | 9.35 UAH', 'Рахунок за період: 20.43',
                         'Чиста економія від батареї: 4.67 UAH'):
            self.assertIn(expected, result)
        without_sale = solar_report(source, SOLAR, 'two_zone', 0, HOUSE, policy).text
        self.assertIn('Рахунок за період: 29.78 UAH', without_sale)
        self.assertIn('Експорт: 9.3530 kWh | 9.35 UAH',
                      solar_report(source, SOLAR, 'two_zone', 1).text)
        with self.assertRaisesRegex(EnergyError, 'Крок'):
            solar_report(MeterSelection(DATA / 'meter_15min.csv', TARIFFS), SOLAR, 'single', 0)

    def test_sale_changes_battery_savings_when_it_reduces_export(self) -> None:
        start = datetime(2026, 1, 15, tzinfo=UTC)
        load = LoadProfile([start], [1], 60)
        generation = LoadProfile([start], [5], 60)
        battery = House.from_dict(load_domain_json(HOUSE)).battery
        tariff = SingleZoneTariff('flat', 'Flat', 'UTC', 1.25)
        policy = DispatchPolicy(1.25, 2.50)
        result = simulate_battery(load, tariff, battery, policy, generation,
                                  export_rate_uah_per_kwh=1)
        self.assertEqual(result.baseline_export_revenue_uah, 4)
        self.assertEqual(result.export_revenue_uah, 1)
        self.assertEqual(result.net_bill_uah, -1)
        self.assertEqual(result.cumulative_savings_uah[-1], result.net_savings_uah)
        self.assertLess(result.net_savings_uah, 0)
        with self.assertRaisesRegex(ValidationError, 'Export rate'):
            simulate_battery(load, tariff, battery, policy, generation,
                             export_rate_uah_per_kwh=float('nan'))

    def test_forecast_excludes_holdout_from_validation_and_ignores_partial_days(self) -> None:
        start = datetime(2026, 1, 15, tzinfo=UTC)
        readings = [MeterReading(start + timedelta(hours=i), 1 if i < 24 else 3)
                    for i in range(48)]
        readings.append(MeterReading(start + timedelta(days=2), 500))
        forecast = forecast_next_day(readings, 60)
        self.assertEqual(forecast.profile.start_time(), start + timedelta(days=3))
        self.assertEqual(forecast.profile.power_kw, [2] * 24)
        self.assertEqual(forecast.profile.energy_kwh(), 48)
        self.assertEqual(forecast.validation_mae_kw, 2)
        with self.assertRaisesRegex(ValueError, 'дві повні доби'):
            forecast_next_day(readings[:24], 60)
        self.assertIn('Прогноз на 2026-01-23', forecast_report(MeterSelection(HOURLY)).text)

    def test_limit_preserves_v2_components_and_scenario_round_trips(self) -> None:
        request = load_scenario(SCENARIO)
        equipment = House.from_dict(load_domain_json(HOUSE))
        house = House(request.house.house_id, request.house.meter, request.house.devices,
                      battery=equipment.battery, solar=equipment.solar)
        request = with_power_limit(replace(request, house=house), 4.5)
        with TemporaryDirectory() as directory:
            restored = load_scenario(save_scenario(Path(directory) / 'saved.json', request))
        self.assertEqual(restored.house.to_dict(), request.house.to_dict())
        self.assertEqual(restored.windows, request.windows)
        self.assertEqual(restored.tariff.to_dict(), request.tariff.to_dict())
        text, before, after = optimization_report(restored, 'greedy')
        self.assertIn('Економія: 4.00 UAH', text)
        fig = plot_optimized_profile(before, after, restored.tariff)
        self.assertEqual(len(fig.axes[0].lines), 2)
        self.assertGreater(len(fig.axes[0].patches), 0)

    def test_forecast_groups_equivalent_timezone_offsets_into_same_utc_days(self) -> None:
        start = datetime(2026, 1, 15, tzinfo=UTC)
        utc_rows = [MeterReading(start + timedelta(hours=i), i % 24) for i in range(48)]
        offset = timezone(timedelta(hours=2))
        local_rows = [MeterReading(r.timestamp.astimezone(offset), r.power_kw) for r in utc_rows]
        utc_forecast = forecast_next_day(utc_rows, 60)
        local_forecast = forecast_next_day(local_rows, 60)
        self.assertEqual(list(local_forecast.profile), list(utc_forecast.profile))
        self.assertEqual(local_forecast.validation_mae_kw, utc_forecast.validation_mae_kw)

    def test_saved_document_restores_registry_and_reproduces_solar_report(self) -> None:
        payload = load_domain_json(SCENARIO)
        registry = payload['tariffs']
        registry['synthetic'] = False
        registry['tariffs']['single'] = load_tariffs(TARIFFS)['single'].to_dict()
        solar = SolarScenario(
            HOURLY, SOLAR, 'two_zone', 1.0, TARIFFS,
            '2026-01-15T00:00:00Z', '2026-01-16T00:00:00Z', HOUSE,
        )
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source = save_domain_json(folder / 'source.json', payload)
            original = replace(load_scenario_document(source), solar=solar)
            saved = save_scenario(folder / 'saved' / 'scenario.json', original)
            restored = load_scenario_document(saved)
        self.assertEqual(restored.solar, solar)
        self.assertEqual(restored.description, payload['description'])
        self.assertFalse(restored.tariffs.synthetic)
        self.assertEqual(tuple(restored.tariffs), ('two_zone', 'single'))
        selection = MeterSelection(solar.meter_csv, solar.tariff_config, solar.date_from,
                                   solar.date_to)
        policy = DispatchPolicy(solar.charge_rate, solar.discharge_rate)
        report = solar_report(selection, solar.generation_csv, solar.import_tariff,
                              solar.sale_rate, solar.battery_house, policy).text
        self.assertIn('Рахунок за період: 20.43 UAH', report)
        self.assertIn('до округлення складових', report)
