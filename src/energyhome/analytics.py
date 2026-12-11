"""Consumption summaries and plots over observed meter intervals."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from itertools import groupby
from math import isclose, isfinite
from statistics import mean
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .core import (
    CostBreakdown, DispatchResult, calculate_cost, compare_tariffs, mean_price,
    merge_cost_breakdowns, profile_metrics,
)
from .dataio import clean_readings
from .domain import LoadProfile, MeterReading, SavingsResult, Tariff

if TYPE_CHECKING:
    from matplotlib.figure import Figure
    from pandas import DataFrame


@dataclass(frozen=True, slots=True)
class ReportSummary:
    """Immutable summary of an energy consumption report."""

    period_start: datetime | None
    period_end_exclusive: datetime | None
    interval_count: int
    energy_kwh: float
    cost_uah: Decimal


@dataclass(frozen=True, slots=True)
class DailySummary:
    """Consumption and observed coverage of a local calendar day."""

    day: date
    interval_count: int
    energy_kwh: float
    cost_uah: Decimal
    coverage_pct: float = 100.0


@dataclass(frozen=True, slots=True)
class WeeklySummary:
    """Consumption of the observed days within one Monday-to-Sunday week."""

    days_count: int
    interval_count: int
    energy_kwh: float
    cost_uah: Decimal


def build_demo1_summary(profile: LoadProfile | None, tariff: Tariff) -> ReportSummary:
    """Take energy and cost from core and period boundaries from the profile."""
    if profile is None or len(profile) == 0:
        return ReportSummary(None, None, 0, 0.0, Decimal("0.00"))

    cost_result = calculate_cost(profile, tariff)
    return ReportSummary(
        period_start=profile.start_time(),
        period_end_exclusive=profile.end_time(),
        interval_count=len(profile),
        energy_kwh=float(cost_result.energy_kwh),
        cost_uah=Decimal(str(cost_result.total_cost)),
    )


def format_console_report(summary: ReportSummary) -> str:
    """Format a report with an exclusive end boundary and two money decimals."""
    if summary.interval_count > 0 and (
        summary.period_start is None or summary.period_end_exclusive is None
    ):
        raise ValueError("Invalid period boundaries")
    if (summary.period_start is None) != (summary.period_end_exclusive is None):
        raise ValueError("Invalid period boundaries")
    if summary.period_start is None:
        period_str = "немає даних"
    else:
        period_str = (
            f"[{summary.period_start.isoformat()}, "
            f"{summary.period_end_exclusive.isoformat()})"
        )
    return (
        f"Період: {period_str}\n"
        f"Інтервалів: {summary.interval_count}\n"
        f"Енергія: {summary.energy_kwh} kWh\n"
        f"Вартість: {summary.cost_uah:.2f} UAH"
    )


class SubProfile:
    """Known intervals with a common duration; gaps remain unfilled."""

    def __init__(self, timestamps: Sequence[datetime], powers: Sequence[float],
                 resolution: int) -> None:
        self.timestamps = tuple(timestamps)
        self.power_kw = tuple(powers)
        self.resolution_minutes = resolution

    def start_time(self) -> datetime | None:
        """Return the first observed interval start."""
        return self.timestamps[0] if self.timestamps else None

    def end_time(self) -> datetime | None:
        """Return the end of the final observed interval."""
        if not self.timestamps:
            return None
        return self.timestamps[-1] + timedelta(minutes=self.resolution_minutes)

    def __iter__(self) -> Iterator[tuple[datetime, float]]:
        return iter(zip(self.timestamps, self.power_kw))

    def __len__(self) -> int:
        return len(self.timestamps)


def _readings(items: Iterable[MeterReading | tuple[datetime, float]]) -> Iterator[MeterReading]:
    for item in items:
        yield item if isinstance(item, MeterReading) else MeterReading(*item)


def _iter_day_results(readings: Iterable[MeterReading | tuple[datetime, float]],
                      tariff: Tariff, step_minutes: int
                      ) -> Iterator[tuple[SubProfile, DailySummary, CostBreakdown]]:
    zone = ZoneInfo(tariff.timezone_name)
    points = clean_readings(_readings(readings), step_minutes, allow_gaps=True)
    total = calculate_cost(None, tariff)
    for day, group in groupby(points, lambda r: r.timestamp.astimezone(zone).date()):
        timestamps, powers = zip(*((r.timestamp, r.power_kw) for r in group))
        profile = SubProfile(timestamps, powers, step_minutes)
        previous = total
        total = merge_cost_breakdowns((total, calculate_cost(profile, tariff)))
        start = datetime.combine(day, time.min, zone).astimezone(timezone.utc)
        end = datetime.combine(day + timedelta(days=1), time.min, zone)
        minutes = (end.astimezone(timezone.utc) - start).total_seconds() / 60
        summary = DailySummary(
            day, len(profile), round(total.energy_kwh - previous.energy_kwh, 4),
            Decimal(str(total.total_cost)) - Decimal(str(previous.total_cost)),
            round(len(profile) * step_minutes / minutes * 100, 2),
        )
        yield profile, summary, total


def daily_summaries(profile: LoadProfile | SubProfile | None,
                    tariff: Tariff) -> list[DailySummary]:
    """Summarize local days with the same rounding and coverage as the streaming API."""
    if profile is None or len(profile) == 0:
        return []
    return list(iter_daily_summaries(profile, tariff, profile.resolution_minutes))


def iter_daily_summaries(readings: Iterable[MeterReading | tuple[datetime, float]],
                         tariff: Tariff, step_minutes: int = 15) -> Iterator[DailySummary]:
    """Keep one local day in memory and carry final rounding between days."""
    for _, summary, _ in _iter_day_results(readings, tariff, step_minutes):
        yield summary


def weekly_summaries(daily_list: Sequence[DailySummary]) -> list[WeeklySummary]:
    """Sum observed dates into Monday-based calendar weeks."""
    weeks: dict[date, list[DailySummary]] = {}
    seen = set()
    for summary in daily_list:
        if summary.day in seen:
            raise ValueError('Daily summaries must contain unique dates')
        seen.add(summary.day)
        monday = summary.day - timedelta(days=summary.day.weekday())
        weeks.setdefault(monday, []).append(summary)
    return [WeeklySummary(
        len(days), sum(d.interval_count for d in days),
        float(sum((Decimal(str(d.energy_kwh)) for d in days), Decimal(0))),
        sum((d.cost_uah for d in days), Decimal('0.00')),
    ) for _, days in sorted(weeks.items())]


def build_annual_report(readings: Iterable[MeterReading], single: Tariff,
                        two: Tariff | None = None, step_minutes: int = 15,
                        date_from: datetime | None = None,
                        date_to: datetime | None = None) -> str:
    """Report observed intervals in [from, to), without retaining a raw year."""
    if any(bound is not None and bound.utcoffset() is None for bound in (date_from, date_to)):
        raise ValueError('Invalid period: boundaries must be timezone-aware')
    begin = date_from.astimezone(timezone.utc) if date_from is not None else None
    end = date_to.astimezone(timezone.utc) if date_to is not None else None
    if begin is not None and end is not None and begin >= end:
        raise ValueError('Period start must precede its end')
    tariffs = (single,) if two is None else (single, two)
    totals = compare_tariffs(None, tariffs)
    selected = (r for r in clean_readings(readings, step_minutes, allow_gaps=True)
                if (begin is None or r.timestamp >= begin)
                and (end is None or r.timestamp < end))
    days = []
    start, peak, power_sum = None, 0.0, 0.0
    for profile, daily, cost in _iter_day_results(selected, single, step_minutes):
        start = start or profile.start_time()
        totals[single.tariff_id] = cost
        if two is not None:
            totals[two.tariff_id] = merge_cost_breakdowns(
                (totals[two.tariff_id], calculate_cost(profile, two)))
        days.append(daily)
        metrics = profile_metrics(profile, single)
        peak = max(peak, metrics.peak_kw)
        power_sum += metrics.mean_power_kw * len(profile)
    if not days:
        raise ValueError('No data in the selected period')
    count = sum(day.interval_count for day in days)
    mean = power_sum / count
    summary = ReportSummary(start, profile.end_time(), count, cost.energy_kwh,
                            Decimal(str(cost.total_cost)))
    missing = (profile.end_time() - start) // timedelta(minutes=step_minutes) - count
    lines = [format_console_report(summary), f'Пік: {peak:g} kW',
             f'Нерівномірність: {peak / mean if mean else "не визначено"}',
             f'Середня ціна: {mean_price(cost) if mean else "не визначено"} UAH/kWh',
             f'Тарифи (UAH), базовий: {single.tariff_id}:']
    lines.extend(f'{key}: {part.total_cost:.2f}' for key, part in totals.items())
    lines.append(f'Пропущено інтервалів у спостереженому періоді: {missing}')
    lines.append('Добові суми: округлення переноситься між днями.')
    lines.append('Добові підсумки: дата | інтервали | kWh | UAH | покриття')
    lines.extend(f'{d.day} | {d.interval_count} | {d.energy_kwh:.4f} | {d.cost_uah:.2f} | '
                 f'{d.coverage_pct:.2f}%' for d in days)
    lines.append('Тижневі підсумки: дні | інтервали | kWh | UAH')
    lines.extend(f'{w.days_count} | {w.interval_count} | {w.energy_kwh:.4f} | {w.cost_uah:.2f}'
                 for w in weekly_summaries(days))
    return '\n'.join(lines)


def _plot_axes(timestamps: Sequence[datetime], zone: object = timezone.utc) -> tuple:
    from matplotlib.dates import AutoDateLocator, DateFormatter
    from matplotlib.figure import Figure

    fig = Figure(figsize=(10, 4))
    ax = fig.subplots()
    if any(not isinstance(t, datetime) or t.utcoffset() is None for t in timestamps):
        raise ValueError('Plot timestamps must be timezone-aware')
    instants = [t.astimezone(timezone.utc) for t in timestamps]
    if any(a >= b for a, b in zip(instants, instants[1:])):
        raise ValueError('Plot timestamps must be strictly increasing')
    locator = AutoDateLocator(tz=zone, minticks=3, maxticks=5)
    offsets = {stamp.astimezone(zone).utcoffset() for stamp in instants}
    dates = '%d.%m\n' if instants and instants[-1] - instants[0] >= timedelta(days=1) else ''
    offsets_label = '\n%z' if len(offsets) > 1 else ''
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(DateFormatter(f'{dates}%H:%M{offsets_label}', tz=zone))
    ax.set_xlabel(f'Час ({zone})')
    ax.set_ylabel('Потужність (kW)')
    ax.grid(True, axis='y', linestyle='--', alpha=0.5)
    return fig, ax, instants


def _check_series(values: Sequence[float], count: int) -> list[float]:
    series = list(values)
    if len(series) != count:
        raise ValueError('Plot series and timestamps must have equal lengths')
    if any(isinstance(v, bool) or not isinstance(v, (int, float))
           or not isfinite(v) or v < 0 for v in series):
        raise ValueError('Plot power must be finite and nonnegative')
    return series


def plot_daily_profile(timestamps: Sequence[datetime], powers_kw: Sequence[float],
                        tariff: Tariff | None = None, output_path: Path | str | None = None,
                        *, step_minutes: int = 15) -> Figure:
    """Plot power and interval-start tariff rates on an absolute datetime axis."""
    zone = ZoneInfo(tariff.timezone_name) if tariff is not None else timezone.utc
    fig, ax, instants = _plot_axes(timestamps, zone)
    powers = _check_series(powers_kw, len(instants))
    if type(step_minutes) is not int or step_minutes <= 0:
        raise ValueError('Plot step must be a positive integer')
    ax.set_title('Добовий профіль навантаження')
    if instants:
        ax.plot(instants, powers, label='Потужність (kW)', color='tab:blue', lw=1.5)
        if tariff is not None:
            right = instants[-1] + timedelta(minutes=step_minutes)
            rates = [tariff.rate_at(t) for t in instants]
            rate_axis = ax.twinx()
            rate_axis.step([*instants, right], [*rates, rates[-1]], where='post',
                           color='tab:orange', alpha=0.7)
            rate_axis.set_ylabel('Тариф (UAH/kWh)')
    if output_path is not None:
        fig.savefig(output_path, bbox_inches='tight')
    return fig


def plot_device_stack(timestamps: Sequence[datetime],
                       device_series: Mapping[str, Sequence[float]] | None = None,
                       total_power_kw: Sequence[float] | None = None,
                       output_path: Path | str | None = None,
                       *, step_minutes: int = 15) -> Figure:
    """Stack supplied device profiles; show only total when no breakdown is known."""
    fig, ax, instants = _plot_axes(timestamps)
    ax.set_title('Навантаження приладів')
    if type(step_minutes) is not int or step_minutes <= 0:
        raise ValueError('Plot step must be a positive integer')
    if instants:
        if not device_series and total_power_kw is None:
            raise ValueError('Device profiles or measured total are required')
        series = {label: _check_series(values, len(instants))
                  for label, values in (device_series or {}).items()}
        total = (_check_series(total_power_kw, len(instants))
                 if total_power_kw is not None else None)
        if series and total is not None:
            if any(not isclose(sum(values[i] for values in series.values()), power,
                               rel_tol=1e-9, abs_tol=1e-9) for i, power in enumerate(total)):
                raise ValueError('Device profiles must sum to the measured total')
        if not series:
            series = {'Загальне навантаження (прилади не визначені)': total}
        bottom = [0.0] * len(instants)
        for label, values in series.items():
            ax.bar(instants, values, bottom=bottom, label=label,
                   width=timedelta(minutes=step_minutes), align='edge')
            bottom = [b + v for b, v in zip(bottom, values)]
        ax.legend(loc='upper right')
    if output_path is not None:
        fig.savefig(output_path, bbox_inches='tight')
    return fig


def plot_optimized_profile(before: LoadProfile, after: LoadProfile, tariff: Tariff) -> Figure:
    """Overlay the two schedules and shade tariff zones at interval boundaries."""
    if (before.timestamps != after.timestamps
            or before.resolution_minutes != after.resolution_minutes):
        raise ValueError('Schedule profiles must use the same grid')
    fig = plot_daily_profile(after.timestamps, after.power_kw, tariff,
                             step_minutes=after.resolution_minutes)
    ax = fig.axes[0]
    if after:
        step = timedelta(minutes=after.resolution_minutes)
        ax.lines[0].set_label('Після оптимізації')
        timeline = [*after.timestamps, after.timestamps[-1] + step]
        ax.lines[0].set_data(timeline, [*after.power_kw, after.power_kw[-1]])
        ax.lines[0].set_drawstyle('steps-post')
        ax.step(timeline, [*before.power_kw, before.power_kw[-1]], where='post',
                linestyle='--', label='До оптимізації')
        colors = {}
        for zone, points in groupby(after.timestamps, tariff.zone_at):
            stamps = list(points)
            first = zone not in colors
            color = colors.setdefault(zone, f'C{len(colors) + 2}')
            ax.axvspan(stamps[0], stamps[-1] + step, color=color, alpha=0.12,
                       label=zone if first else None)
        ax.legend(loc='best')
    fig.set_size_inches(6, 3.4)
    ax.set_title('Навантаження до й після оптимізації')
    return fig


@dataclass(frozen=True, slots=True)
class DayAheadForecast:
    """Forecast for the next UTC day and error on the last complete historical day."""

    profile: LoadProfile
    training_days: int
    validation_day: date
    validation_mae_kw: float


def forecast_next_day(readings: Iterable[MeterReading], step_minutes: int) -> DayAheadForecast:
    """Average power by UTC hour using up to seven complete days of history."""
    if type(step_minutes) is not int or step_minutes <= 0 or 60 % step_minutes:
        raise ValueError('Forecast needs an input step that divides one hour')
    days: deque[tuple[date, tuple[float, ...]]] = deque(maxlen=8)
    observed_day = None
    step = timedelta(minutes=step_minutes)
    per_hour = 60 // step_minutes
    def utc_readings() -> Iterator[MeterReading]:
        for reading in readings:
            if reading.timestamp.utcoffset() is None:
                raise ValueError('Forecast requires timezone-aware timestamps')
            yield MeterReading(reading.timestamp.astimezone(timezone.utc), reading.power_kw)

    for observed_day, readings_of_day in groupby(utc_readings(), lambda r: r.timestamp.date()):
        midnight = datetime.combine(observed_day, time.min, timezone.utc)
        points = list(readings_of_day)
        if len(points) != 24 * per_hour or any(
            point.timestamp != midnight + index * step for index, point in enumerate(points)
        ):
            continue
        hourly = tuple(mean(p.power_kw for p in points[i:i + per_hour])
                       for i in range(0, len(points), per_hour))
        days.append((observed_day, hourly))
    if len(days) < 2 or observed_day is None:
        raise ValueError('Для прогнозу потрібні щонайменше дві повні доби історії (UTC).')

    validation_day, actual = days.pop()
    validation_prediction = tuple(map(mean, zip(*(powers for _, powers in days))))
    mae = mean(abs(value - predicted) for value, predicted in zip(actual, validation_prediction))
    days.append((validation_day, actual))
    training = tuple(days)[-7:]
    prediction = tuple(map(mean, zip(*(powers for _, powers in training))))
    target = datetime.combine(observed_day + timedelta(days=1), time.min, timezone.utc)
    profile = LoadProfile([target + timedelta(hours=i) for i in range(24)], prediction, 60)
    return DayAheadForecast(profile, len(training), validation_day, mae)


FRAME_COLUMNS = ('power_kw', 'energy_kwh', 'date', 'hour', 'day_of_week')


def profile_to_dataframe(readings: Iterable[MeterReading | tuple[datetime, float]],
                         step_minutes: int = 15, timezone_name: str = 'Europe/Kyiv',
                         start: datetime | None = None,
                         end: datetime | None = None) -> DataFrame:
    """Convert observed intervals in [start, end) to a UTC-indexed DataFrame.

    Rows keep the input order; date/hour/day_of_week (0 = Monday) are local to
    `timezone_name`. Only the selected period is materialised; gaps stay absent.
    """
    import pandas as pd

    step = getattr(readings, 'resolution_minutes', step_minutes)
    if type(step) is not int or step <= 0:
        raise ValueError('Step must be a positive integer')
    rows = [(r.timestamp, r.power_kw) for r in _readings(readings)
            if (start is None or r.timestamp >= start) and (end is None or r.timestamp < end)]
    if any(t.utcoffset() is None for t, _ in rows):
        raise ValueError('Timestamps must be timezone-aware')
    index = pd.DatetimeIndex([t.astimezone(timezone.utc) for t, _ in rows],
                             dtype='datetime64[ns, UTC]', name='timestamp')
    if not index.is_monotonic_increasing or not index.is_unique:
        raise ValueError('Timestamps must be unique and increasing')
    power = pd.Series([p for _, p in rows], index=index, dtype='float64')
    local = index.tz_convert(timezone_name)
    frame = pd.DataFrame({'power_kw': power, 'energy_kwh': power * step / 60,
                          'date': local.date, 'hour': local.hour,
                          'day_of_week': local.dayofweek}, index=index)
    frame.attrs['step_minutes'] = step
    return frame


def dataframe_summary(frame: DataFrame, freq: str = 'D',
                      timezone_name: str = 'Europe/Kyiv') -> DataFrame:
    """Resample by local calendar periods, splitting readings at period boundaries.

    Frames without interval length metadata are grouped by timestamp.
    """
    import numpy as np
    import pandas as pd

    local = frame.tz_convert(timezone_name).sort_index()
    step = frame.attrs.get('step_minutes')
    if not len(local.index):
        return pd.DataFrame(index=local.index, data={
            'energy_kwh': pd.Series(dtype=float), 'mean_power_kw': pd.Series(dtype=float),
            'peak_kw': pd.Series(dtype=float), 'intervals': pd.Series(dtype='int64'),
        })
    if step is None:
        return local.resample(freq).agg(
            energy_kwh=('energy_kwh', 'sum'), mean_power_kw=('power_kw', 'mean'),
            peak_kw=('power_kw', 'max'), intervals=('power_kw', 'count'))

    starts = local.index.as_unit('ns')
    duration = pd.Timedelta(minutes=step)
    ends = starts + duration
    span = pd.DatetimeIndex([starts[0], ends[-1] - pd.Timedelta(nanoseconds=1)],
                            name=starts.name)
    periods = pd.Series(index=span, dtype='float64').resample(freq)
    labels = periods.size().index
    if periods.closed == 'right':
        midnights = labels.tz_localize(None) + pd.Timedelta(days=1)
        boundaries = midnights.tz_localize(timezone_name, ambiguous=True,
                                           nonexistent='shift_forward')
    else:
        next_boundary = pd.date_range(labels[-1], periods=2, freq=freq)[-1]
        boundaries = labels[1:].insert(len(labels) - 1, next_boundary)

    first_bucket = boundaries.searchsorted(starts, side='right')
    last_bucket = boundaries.searchsorted(ends, side='left')
    counts = last_bucket - first_bucket + 1
    rows = np.repeat(np.arange(len(local)), counts)
    fragment_offsets = np.arange(len(rows)) - np.repeat(counts.cumsum() - counts, counts)
    buckets = first_bucket[rows] + fragment_offsets

    edges = boundaries.insert(0, starts[0]).as_unit('ns').asi8
    left = np.maximum(starts.asi8[rows], edges[buckets])
    right = np.minimum(ends.asi8[rows], edges[buckets + 1])
    fractions = (right - left) / duration.value
    fragments = local[['energy_kwh', 'power_kw']].iloc[rows].set_axis(labels[buckets])
    fragments['energy_kwh'] *= fractions
    fragments['weighted_power'] = fragments['power_kw'] * fractions
    fragments['coverage'] = np.where(fragments['power_kw'].notna(), fractions, 0)
    summary = fragments.groupby(level=0).agg(
        energy_kwh=('energy_kwh', 'sum'), weighted_power=('weighted_power', 'sum'),
        coverage=('coverage', 'sum'), peak_kw=('power_kw', 'max'), intervals=('power_kw', 'count'),
    ).reindex(labels)
    summary['mean_power_kw'] = summary.pop('weighted_power') / summary.pop('coverage')
    summary['energy_kwh'] = summary['energy_kwh'].fillna(0)
    summary['intervals'] = summary['intervals'].fillna(0).astype('int64')
    return summary[['energy_kwh', 'mean_power_kw', 'peak_kw', 'intervals']]


def rolling_stats(frame: DataFrame, window: int,
                  min_periods: int | None = None) -> DataFrame:
    """Rolling mean and peak power over `window` observed intervals (rows)."""
    if type(window) is not int or window <= 0:
        raise ValueError('Window must be a positive integer')
    minimum = window if min_periods is None else min_periods
    rolling = frame['power_kw'].rolling(window, min_periods=minimum)
    return rolling.mean().to_frame('rolling_mean_kw').assign(rolling_peak_kw=rolling.max())


def _pivot_step(frame: DataFrame) -> int:
    """Validate finite, consistent, nonoverlapping W5 intervals before aggregation."""
    import numpy as np
    import pandas as pd

    step = frame.attrs.get('step_minutes')
    if (type(step) is not int or step <= 0
            or not {'power_kw', 'energy_kwh'}.issubset(frame.columns)
            or not isinstance(frame.index, pd.DatetimeIndex) or frame.index.tz is None):
        raise ValueError('Expected a W5 frame with an aware index and positive step_minutes')
    if (frame.index.hasnans or not frame.index.is_unique or not frame.index.is_monotonic_increasing
            or (frame.index[1:] < frame.index[:-1] + pd.Timedelta(minutes=step)).any()):
        raise ValueError('Intervals must be increasing, unique and nonoverlapping')
    values = frame[['power_kw', 'energy_kwh']]
    if any(not pd.api.types.is_numeric_dtype(t) or pd.api.types.is_bool_dtype(t)
           or pd.api.types.is_complex_dtype(t)
           for t in values.dtypes):
        raise ValueError('Power and energy must be numeric')
    if (not np.isfinite(values.to_numpy(dtype=float)).all() or (values < 0).any().any()
            or not np.allclose(values.energy_kwh, values.power_kw * step / 60,
                               rtol=1e-12, atol=1e-12)):
        raise ValueError('Power and energy must be finite, nonnegative and consistent')
    return step


def group_day_hour(frame: DataFrame, timezone_name: str = 'Europe/Kyiv') -> DataFrame:
    """Group local date/hour into observed kWh, coverage hours and weighted mean kW.

    Bin edges advance in UTC so missing or repeated local midnights are unambiguous.
    """
    import numpy as np
    import pandas as pd

    zone = ZoneInfo(timezone_name)
    step = _pivot_step(frame)
    local = frame.index.union(frame.index + pd.Timedelta(minutes=step)).tz_convert(zone)
    offsets = local.tz_localize(None).as_unit('ns').asi8 - local.as_unit('ns').asi8
    unit = 3_600_000_000_000 if step < 1440 else 60_000_000_000
    freq = f'{np.gcd.reduce(offsets, initial=unit)}ns'
    hourly = dataframe_summary(frame, freq, 'UTC')
    coverage = dataframe_summary(frame.assign(power_kw=1.0, energy_kwh=step / 60), freq, 'UTC')
    hourly['observed_hours'] = coverage['energy_kwh']
    stamps = hourly.index.tz_convert(zone)
    grouped = hourly.assign(date=stamps.date, hour=stamps.hour).groupby(
        ['date', 'hour'], sort=True)[['energy_kwh', 'observed_hours']].sum()
    grouped['mean_power_kw'] = (grouped.energy_kwh / grouped.observed_hours).fillna(0.0)
    grouped.attrs = {'timezone': timezone_name, 'missing_policy': 'zero observed contribution'}
    return grouped


def pivot_day_hour(frame: DataFrame, timezone_name: str = 'Europe/Kyiv') -> DataFrame:
    """Return date x 0..23 mean kW; missing cells display zero, not inferred measurements."""
    table = group_day_hour(frame, timezone_name).reset_index().pivot(
        index='date', columns='hour', values='mean_power_kw').reindex(columns=range(24)).fillna(0.0)
    table.attrs = {'unit': 'kW', 'timezone': timezone_name,
                   'missing_policy': '0 display; consult group_day_hour.observed_hours'}
    return table


def pivot_device_day(frames: Mapping[str, DataFrame],
                     timezone_name: str = 'Europe/Kyiv') -> DataFrame:
    """Return device x local date observed kWh from explicitly labelled device frames."""
    import pandas as pd

    ZoneInfo(timezone_name)
    daily = {}
    for device_id, frame in frames.items():
        if not isinstance(device_id, str) or not device_id.strip():
            raise ValueError('Device IDs must be nonempty strings')
        sum_by_hour = group_day_hour(frame, timezone_name).energy_kwh
        daily[device_id] = sum_by_hour.groupby(level='date').sum()
    table = pd.DataFrame(daily).T
    if len(table.columns):
        days = pd.date_range(min(table.columns), max(table.columns), freq='D').date
        table = table.reindex(columns=days)
    table = table.fillna(0.0).astype('float64').rename_axis(index='device_id', columns='date')
    table.attrs = {'unit': 'kWh', 'timezone': timezone_name,
                   'missing_policy': '0 observed contribution; no device inference'}
    return table


def compare_schedule_summary(before: LoadProfile, after: LoadProfile,
                             savings: SavingsResult) -> DataFrame:
    """Compare matching grids; savings rows mean before minus after, including signed kW."""
    import pandas as pd

    if (before.timestamps != after.timestamps
            or before.resolution_minutes != after.resolution_minutes):
        raise ValueError('Before/after profiles must share the same period and interval grid')
    costs = [savings.baseline_cost_uah, savings.optimized_cost_uah, savings.savings_uah]
    if (any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v)
            for v in costs) or min(costs[:2]) < 0
            or not isclose(costs[0] - costs[1], costs[2], rel_tol=0, abs_tol=1e-8)):
        raise ValueError('SavingsResult must contain finite, consistent UAH totals')
    energy = [sum((Fraction(str(p)) for _, p in profile), Fraction(0))
              * Fraction(profile.resolution_minutes, 60) for profile in (before, after)]
    peaks = [profile.peak_kw() for profile in (before, after)]
    table = pd.DataFrame({'cost_uah': costs,
                          'energy_kwh': [round(float(v), 4)
                                         for v in (*energy, energy[0] - energy[1])],
                          'peak_kw': [*peaks, peaks[0] - peaks[1]]},
                         index=pd.Index(['before', 'after', 'savings'], name='scenario'),
                         dtype='float64')
    table.attrs = {'delta': 'before - after; cost saving is not energy saving',
                   'units': {'cost_uah': 'UAH', 'energy_kwh': 'kWh', 'peak_kw': 'kW'}}
    return table


def _finish_plot(fig, ax, has_data, output_path) -> Figure:
    if not has_data:
        ax.text(0.5, 0.5, "Немає даних", ha="center", va="center")
    if output_path is not None:
        fig.savefig(output_path, bbox_inches="tight")
    return fig


def plot_heatmap(
    pivot_df: DataFrame,
    output_path: Path | str | None = None,
    *,
    title: str = "Теплова карта навантаження (день × година)",
) -> Figure:
    """Побудувати теплову карту день × година з pivot-таблиці W6."""
    from matplotlib.figure import Figure

    fig = Figure(figsize=(10, 4))
    ax = fig.subplots()
    ax.set(title=title, xlabel="Година доби", ylabel="Дата")
    if not pivot_df.empty:
        image = ax.imshow(pivot_df.to_numpy(dtype=float), origin="lower", aspect="auto",
                          interpolation="nearest")
        unit = pivot_df.attrs.get("unit", "kW")
        fig.colorbar(image, ax=ax, label=f"Середня потужність ({unit})")
        ax.set_xticks(range(len(pivot_df.columns)), pivot_df.columns.astype(str))
        ax.set_yticks(range(len(pivot_df.index)), pivot_df.index.astype(str))
    return _finish_plot(fig, ax, not pivot_df.empty, output_path)


def plot_histogram(
    values: Sequence[float],
    *,
    bins: int | Sequence[float] = 10,
    unit: str = "kW",
    title: str = "Розподіл навантаження",
    output_path: Path | str | None = None,
) -> Figure:
    """Побудувати гістограму розподілу навантаження."""
    from matplotlib.figure import Figure

    fig = Figure(figsize=(8, 4))
    ax = fig.subplots()
    ax.set(title=title, xlabel=f"Значення ({unit})", ylabel="Кількість інтервалів")
    series = [value for value in map(float, (v for v in values if v is not None))
              if isfinite(value)]
    if series:
        ax.hist(series, bins=bins, edgecolor="black")
        ax.grid(True, axis="y", linestyle="--", alpha=0.5)
    return _finish_plot(fig, ax, bool(series), output_path)


def battery_scenario_summary(battery_result: DispatchResult) -> DataFrame:
    """Порівняти потоки й витрати; delta показує різницю до та після."""
    import pandas as pd

    flows = battery_result.flows
    baseline_import = battery_result.baseline_grid_import_kwh
    baseline_export = battery_result.baseline_grid_export_kwh
    if baseline_import is None or baseline_export is None:
        if flows.generation_kwh:
            raise ValueError("Для сонячного сценарію потрібні потоки до встановлення батареї")
        baseline_import, baseline_export = flows.load_kwh, 0.0
    restoration = battery_result.restoration_cost_uah
    final_soc = battery_result.battery.soc_kwh[-1]
    table = pd.DataFrame({
        "cost_uah": [battery_result.baseline_cost_uah, battery_result.cost_uah,
                     battery_result.net_savings_uah],
        "grid_import_kwh": [baseline_import, flows.grid_import_kwh,
                            baseline_import - flows.grid_import_kwh],
        "grid_export_kwh": [baseline_export, flows.grid_export_kwh,
                            baseline_export - flows.grid_export_kwh],
        "final_soc_kwh": [0.0, final_soc, -final_soc],
        "restoration_cost_uah": [0.0, restoration, -restoration],
        "export_revenue_uah": [battery_result.baseline_export_revenue_uah,
                               battery_result.export_revenue_uah,
                               battery_result.baseline_export_revenue_uah
                               - battery_result.export_revenue_uah],
    }, index=pd.Index(["no_battery", "battery", "delta"], name="scenario"), dtype="float64")
    table.attrs["units"] = {
        column: "UAH" if column.endswith("_uah") else "kWh" for column in table.columns
    }
    table.attrs["delta"] = "no_battery - battery; cost_uah delta includes restoration and sales"
    return table


def plot_savings_curve(
    cumulative_savings_uah: Sequence[float],
    *,
    timestamps: Sequence[datetime] | None = None,
    output_path: Path | str | None = None,
    title: str = "Кумулятивна економія (UAH)",
) -> Figure:
    """Побудувати криву накопиченої економії симуляції."""
    from matplotlib.figure import Figure

    values = [float(value) for value in cumulative_savings_uah]
    if timestamps is not None and len(timestamps) != len(values):
        raise ValueError("Кожному значенню економії має відповідати одна часова мітка")
    fig = Figure(figsize=(10, 4))
    ax = fig.subplots()
    ax.set(title=title, ylabel="Економія (UAH)",
           xlabel="Час" if timestamps is not None else "Інтервал")
    if values:
        x = timestamps if timestamps is not None else range(1, len(values) + 1)
        ax.plot(x, values, marker="o", markersize=3)
        ax.axhline(0.0, linestyle="--", linewidth=0.8, alpha=0.6)
        ax.grid(True, axis="y", linestyle="--", alpha=0.5)
    return _finish_plot(fig, ax, bool(values), output_path)
