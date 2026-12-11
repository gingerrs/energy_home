"""Build the tariff, solar and forecast views for the EnergyHome window."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .analytics import forecast_next_day, plot_daily_profile
from .cli import load_tariffs, read_meter_period
from .core import DispatchPolicy, compare_meter_tariffs, simulate_battery
from .dataio import load_domain_json
from .domain import EnergyError, House, LoadProfile, MeterReading

if TYPE_CHECKING:
    from matplotlib.figure import Figure


@dataclass(frozen=True, slots=True)
class MeterSelection:
    """The source, time filter and tariff configuration shared by the window."""

    csv: Path
    configuration: Path | None = None
    start: str | None = None
    end: str | None = None


@dataclass(frozen=True, slots=True)
class BonusReport:
    """A read-only text report with an optional plot."""

    text: str
    figure: Figure | None = None


def tariff_report(selection: MeterSelection) -> BonusReport:
    """Recommend the lowest bill among all configured plans on observed intervals."""
    tariffs = load_tariffs(selection.configuration)
    if len(tariffs) < 2:
        raise EnergyError('Для порівняння потрібні хоча б два тарифи в конфігурації.')
    step, readings = read_meter_period(selection.csv, selection.start, selection.end)
    results = compare_meter_tariffs(readings, step, tariffs.values())
    cheapest = min(part.total_cost for part in results.values())
    winners = [key for key, part in results.items() if part.total_cost == cheapest]
    lines = [f'Враховане споживання: {next(iter(results.values())).energy_kwh:.4f} kWh']
    lines.extend(f'{key}: {part.total_cost:.2f} UAH' for key, part in results.items())
    label = 'Найдешевший тариф' if len(winners) == 1 else 'Однакова мінімальна вартість'
    lines.append(f'{label}: {", ".join(winners)}')
    return BonusReport('\n'.join(lines))


def _profile(rows: list[MeterReading], step: int) -> LoadProfile:
    return LoadProfile([r.timestamp for r in rows], [r.power_kw for r in rows], step)


def solar_report(selection: MeterSelection, solar_csv: Path, tariff_id: str, sale_rate: float,
                 battery_house: Path | None = None,
                 policy: DispatchPolicy | None = None) -> BonusReport:
    """Evaluate a solar CSV on its overlapping meter period, with optional storage."""
    step, readings = read_meter_period(selection.csv, selection.start, selection.end)
    solar_step, generated = read_meter_period(
        solar_csv, selection.start, selection.end, power_column='generation_kw',
    )
    if step != solar_step:
        raise EnergyError('Крок вимірювань і сонячного профілю має збігатися.')
    consumption, generation = list(readings), list(generated)
    if not consumption or not generation:
        raise EnergyError('Немає даних навантаження й генерації за вибраний період.')
    first = max(consumption[0].timestamp, generation[0].timestamp)
    last = min(consumption[-1].timestamp, generation[-1].timestamp)
    if first > last:
        raise EnergyError('Періоди навантаження й сонячної генерації не перетинаються.')
    load = _profile([r for r in consumption if first <= r.timestamp <= last], step)
    solar = _profile([r for r in generation if first <= r.timestamp <= last], step)
    if not load or load.timestamps != solar.timestamps:
        raise EnergyError('Мітки часу навантаження й сонячної генерації мають збігатися.')
    tariffs = load_tariffs(selection.configuration)
    if tariff_id not in tariffs:
        raise EnergyError(f'Невідомий тариф: {tariff_id}')
    battery = None
    if battery_house is not None:
        battery = House.from_dict(load_domain_json(battery_house)).battery
        if battery is None:
            raise EnergyError('У конфігурації будинку немає батареї.')
    result = simulate_battery(load, tariffs[tariff_id], battery, policy, solar,
                              export_rate_uah_per_kwh=sale_rate)
    flows = result.flows
    lines = [f'Період UTC: {first:%Y-%m-%d %H:%M} → {load.end_time():%Y-%m-%d %H:%M}',
             f'Тариф імпорту: {tariff_id} | Ставка експорту: {sale_rate:g} UAH/kWh',
             f'Навантаження: {flows.load_kwh:.4f} kWh',
             f'Сонячна генерація: {flows.generation_kwh:.4f} kWh',
             f'Імпорт: {flows.grid_import_kwh:.4f} kWh | {result.cost_uah:.2f} UAH',
             f'Експорт: {flows.grid_export_kwh:.4f} kWh | {result.export_revenue_uah:.2f} UAH',
             f'Рахунок за період: {result.net_bill_uah:.2f} UAH',
             'Підсумок обчислено до округлення складових до копійок.']
    if battery is not None:
        lines += [f'Заряд: {result.battery.soc_kwh[0]:.2f} → '
                  f'{result.battery.soc_kwh[-1]:.2f} kWh',
                  f'Відновлення заряду: {result.restoration_cost_uah:.2f} UAH',
                  f'Чиста економія від батареї: {result.net_savings_uah:.2f} UAH']
    return BonusReport('\n'.join(lines))


def forecast_report(selection: MeterSelection) -> BonusReport:
    """Render the 24-hour load forecast and its historical holdout error."""
    step, readings = read_meter_period(selection.csv, selection.start, selection.end)
    forecast = forecast_next_day(readings, step)
    profile = forecast.profile
    lines = [f'Прогноз на {profile.start_time():%Y-%m-%d} (UTC)',
             f'Енергія за добу: {profile.energy_kwh():.4f} kWh',
             f'Повних діб для прогнозу: {forecast.training_days}',
             f'Середня абсолютна похибка за {forecast.validation_day}: '
             f'{forecast.validation_mae_kw:.4f} kW', '',
             'UTC | Прогноз, kW']
    lines += [f'{timestamp:%H:%M} | {power:.4f}' for timestamp, power in profile]
    figure = plot_daily_profile(profile.timestamps, profile.power_kw, step_minutes=60)
    figure.axes[0].set_title('Прогноз навантаження на добу')
    return BonusReport('\n'.join(lines), figure)
