from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from itertools import accumulate, islice, product, repeat
from math import floor, isfinite, prod
from typing import TYPE_CHECKING

from energyhome.domain import (
    BatterySpec, CyclicDevice, EnergyError, EnergyFlows, LoadProfile, MeterReading,
    OptimizationRequest, OptimizationResult, SavingsResult, Schedule, ScheduleConflictError,
    ScheduledRun, Tariff, ValidationError,
)

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray


@dataclass(frozen=True)
class CostBreakdown:
    energy_kwh: float
    total_cost: float
    average_price: float
    zone_energy: dict[str, float]
    zone_cost: dict[str, float]
    _raw_energy: dict[str, Fraction] | None = field(default=None, repr=False, compare=False)
    _raw_cost: dict[str, Fraction] | None = field(default=None, repr=False, compare=False)
    _tariff_config: dict[str, object] | None = field(default=None, repr=False, compare=False)


def _money(value: Fraction) -> float:
    """Round signed UAH half up to cents, without intermediate float rounding."""
    rounded = floor(abs(value) * 100 + Fraction(1, 2)) / 100
    return -rounded if value < 0 and rounded else rounded


def _breakdown(energy: dict[str, Fraction], costs: dict[str, Fraction],
               tariff_config: dict[str, object] | None) -> CostBreakdown:
    """Build a display result while retaining exact values for later reducers."""
    total_energy, total_cost = round(float(sum(energy.values())), 4), _money(sum(costs.values()))
    return CostBreakdown(
        total_energy, total_cost,
        round(total_cost / total_energy, 4) if total_energy else 0.0,
        {zone: round(float(value), 4) for zone, value in energy.items()} or {'single': 0.0},
        {zone: _money(value) for zone, value in costs.items()} or {'single': 0.0},
        _raw_energy=dict(energy), _raw_cost=dict(costs), _tariff_config=tariff_config,
    )


def _cost_for_intervals(
    readings: Iterable[tuple[datetime, float | Fraction]], tariff: Tariff, step: Fraction,
) -> CostBreakdown:
    """Accumulate exact energy and charges at the tariff of each interval start."""
    energy, costs = {}, {}
    for timestamp, power_kw in readings:
        zone = tariff.zone_at(timestamp)
        power = power_kw if isinstance(power_kw, Fraction) else Fraction(str(power_kw))
        value = power * step
        energy[zone] = energy.get(zone, Fraction(0)) + value
        cost = value * Fraction(str(tariff.rate_at(timestamp)))
        costs[zone] = costs.get(zone, Fraction(0)) + cost
    return _breakdown(energy, costs, deepcopy(vars(tariff)) | {'__type__': type(tariff)})


def calculate_cost(profile: LoadProfile | None, tariff: Tariff) -> CostBreakdown:
    """Calculate observed interval costs through the tariff API; never round chunks early."""
    step = Fraction(profile.resolution_minutes, 60) if profile else Fraction()
    return _cost_for_intervals(profile or (), tariff, step)


def _numpy_energy(profile: LoadProfile | None) -> NDArray[np.object_]:
    """Build exact interval kWh; object arithmetic preserves decimal input semantics."""
    import numpy as np

    if profile is None or not len(profile):
        return np.empty(0, dtype=object)
    powers = np.fromiter((Fraction(str(p)) for p in profile.power_kw), dtype=object)
    return powers * Fraction(profile.resolution_minutes, 60)


def _numpy_rates(profile: LoadProfile | None, tariff: Tariff) -> NDArray[np.object_]:
    """Keep the tariff API authoritative, including local-time boundaries and errors."""
    import numpy as np

    if profile is None:
        return np.empty(0, dtype=object)
    return np.fromiter((Fraction(str(tariff.rate_at(t))) for t, _ in profile), dtype=object)


def calculate_cost_numpy(profile: LoadProfile | None, tariff: Tariff) -> CostBreakdown:
    """Reduce masked NumPy interval arrays, retaining exact totals for Python reducers."""
    import numpy as np

    energy, costs = {}, {}
    values = _numpy_energy(profile)
    if values.size:
        zones = np.fromiter((tariff.zone_at(t) for t, _ in profile), dtype=object)
        charges = values * _numpy_rates(profile, tariff)
        for zone in dict.fromkeys(zones):
            mask = zones == zone
            energy[zone], costs[zone] = values[mask].sum(), charges[mask].sum()
    return _breakdown(energy, costs, deepcopy(vars(tariff)) | {'__type__': type(tariff)})


def cumulative_energy(profile: LoadProfile | None) -> NDArray[np.float64]:
    """Return inclusive prefix kWh (4 decimals); round each exact sum, never increments."""
    import numpy as np

    return np.fromiter((round(float(v), 4) for v in np.cumsum(_numpy_energy(profile))),
                       dtype=np.float64)


def cumulative_cost(profile: LoadProfile | None, tariff: Tariff) -> NDArray[np.float64]:
    """Return inclusive prefix UAH (half-up cents), with no intermediate money rounding."""
    import numpy as np

    charges = _numpy_energy(profile) * _numpy_rates(profile, tariff)
    return np.fromiter((_money(v) for v in np.cumsum(charges)), dtype=np.float64)


class SearchLimitError(EnergyError):
    """The candidate grid exceeds the configured exact search budget."""


def baseline_schedule(request: OptimizationRequest) -> Schedule:
    """Build the original schedule using elapsed minutes on the UTC timeline."""
    start = request.period[0].astimezone(UTC)
    devices = request.house.devices
    return Schedule(
        (ScheduledRun(d.device_id, start + timedelta(minutes=d.start_minute), d.cycle_minutes)
         for d in devices if isinstance(d, CyclicDevice)),
        device_ids=(d.device_id for d in devices),
    )


def _schedule_load(
    request: OptimizationRequest, schedule: Schedule,
) -> tuple[list[datetime], list[Fraction]]:
    """Build exact interval loads for a complete schedule, including the original."""
    step = request.step_minutes
    if type(step) is not int or step <= 0:
        raise ValidationError('Step must be a positive integer')
    period = request.period
    if not isinstance(period, (tuple, list)) or len(period) != 2 or any(
            not isinstance(t, datetime) or t.utcoffset() is None for t in period):
        raise ValidationError('Horizon requires timezone-aware boundaries')
    start, end = (t.astimezone(UTC) for t in period)
    interval = timedelta(minutes=step)
    count, remainder = divmod(end - start, interval)
    if count <= 0 or remainder:
        raise ValidationError('Horizon must contain a positive whole number of steps')

    runs = {run.device_id: run for run in schedule}
    cycle_ids = {d.device_id for d in request.house.devices if isinstance(d, CyclicDevice)}
    if runs.keys() != cycle_ids or len(runs) != len(schedule):
        raise ScheduleConflictError('Profile requires one run per cyclic device')
    offsets = range(0, count * step, step)
    loads = [Fraction()] * count
    for device in request.house.devices:
        power = Fraction(str(device.power_kw))
        if isinstance(device, CyclicDevice):
            run = runs[device.device_id]
            first, remainder = divmod(run.start - start, interval)
            duration, extra_minutes = divmod(run.duration, step)
            if run.duration != device.cycle_minutes:
                raise ScheduleConflictError(f'Cycle duration changed for {device.device_id}')
            if first < 0 or first + duration > count or remainder or extra_minutes:
                raise ScheduleConflictError(f'Cycle for {device.device_id} is outside the grid')
            slots = range(first, first + duration)
        else:
            slots = (i for i, offset in enumerate(offsets) if device.is_on(offset))
        for i in slots:
            loads[i] += power
    return [start + timedelta(minutes=i) for i in offsets], loads


def schedule_profile(request: OptimizationRequest, schedule: Schedule) -> LoadProfile:
    """Build a complete load profile on the request grid."""
    timestamps, loads = _schedule_load(request, schedule)
    return LoadProfile(timestamps, map(float, loads), request.step_minutes)


def _schedule_costs(
    request: OptimizationRequest, schedule: Schedule,
) -> tuple[Schedule, CostBreakdown, CostBreakdown]:
    """Return the original schedule and both cost breakdowns after validation."""
    schedule.validate(request.house, request.windows, request.period, request.step_minutes)
    baseline = baseline_schedule(request)
    step = Fraction(request.step_minutes, 60)

    def cost_for(plan: Schedule) -> CostBreakdown:
        timestamps, loads = _schedule_load(request, plan)
        return _cost_for_intervals(zip(timestamps, loads, strict=True), request.tariff, step)

    before, after = cost_for(baseline), cost_for(schedule)
    return baseline, before, after


def _schedule_savings(baseline: Schedule, schedule: Schedule, before: CostBreakdown,
                      after: CostBreakdown) -> SavingsResult:
    """Present savings as the difference of the displayed schedule costs."""
    saved = round(before.total_cost - after.total_cost, 2)
    old_runs = {run.device_id: run for run in baseline}
    moved = tuple((old_runs[r.device_id], r) for r in schedule if old_runs[r.device_id] != r)
    return SavingsResult(before.total_cost, after.total_cost, saved,
                         saved / before.total_cost * 100 if before.total_cost else 0.0,
                         before.energy_kwh, after.energy_kwh, moved)


def evaluate_schedule(request: OptimizationRequest, schedule: Schedule) -> SavingsResult:
    """Validate a proposed schedule and compare its energy and costs with the original."""
    baseline, before, after = _schedule_costs(request, schedule)
    return _schedule_savings(baseline, schedule, before, after)


def _schedule_choices(
    request: OptimizationRequest, limit: int | None = None,
) -> tuple[tuple[str, ...], list[list[tuple[Fraction, ScheduledRun]]]]:
    house, step = request.house, request.step_minutes
    Schedule().validate(house, request.windows, request.period, step, require_all=False)
    start, end = (t.astimezone(UTC) for t in request.period)
    horizon = (end - start) // timedelta(minutes=1)
    devices = tuple(d.device_id for d in house.devices)
    starts = []
    for d in house.devices:
        if not isinstance(d, CyclicDevice):
            continue
        window = request.windows.get(d.device_id)
        lo = (window.earliest_minute + step - 1) // step * step if window else 0
        hi = min(window.latest_minute, horizon - d.cycle_minutes) if window else (
            horizon - d.cycle_minutes)
        offsets = range(lo, hi + 1, step)
        if not offsets or d.cycle_minutes % step:
            raise ScheduleConflictError(f'No full cycle fits the allowed starts for {d.device_id}')
        starts.append((d, offsets))
    count = prod(len(offsets) for _, offsets in starts)
    if limit is not None and count > limit:
        raise SearchLimitError(f'{count} combinations exceed the exact limit of {limit}')
    charge = [Fraction(str(request.tariff.rate_at(start + timedelta(minutes=i))))
              * Fraction(step, 60) for i in range(0, horizon, step)]
    prefix = list(accumulate(charge, initial=Fraction()))
    choices = []
    for d, offsets in sorted(starts, key=lambda entry: (len(entry[1]), entry[0].device_id)):
        power = Fraction(str(d.power_kw))
        duration = d.cycle_minutes // step
        options = [
            ((prefix[i // step + duration] - prefix[i // step]) * power,
             ScheduledRun(d.device_id, start + timedelta(minutes=i), d.cycle_minutes))
            for i in offsets
        ]
        choices.append(sorted(options, key=lambda entry: (entry[0], entry[1].start)))
    return devices, choices


def _valid_schedule(request: OptimizationRequest, schedule: Schedule,
                    *, require_all: bool = True) -> bool:
    try:
        schedule.validate(request.house, request.windows, request.period, request.step_minutes,
                          require_all=require_all)
    except ScheduleConflictError:
        return False
    return True


def _optimization_result(request: OptimizationRequest, schedule: Schedule) -> OptimizationResult:
    baseline, before, after = _schedule_costs(request, schedule)
    if (sum((after._raw_cost or {}).values()) > sum((before._raw_cost or {}).values())
            and _valid_schedule(request, baseline)):
        schedule, after = baseline, before
    return OptimizationResult(schedule, _schedule_savings(baseline, schedule, before, after),
                              baseline)


def optimize_greedy(request: OptimizationRequest) -> OptimizationResult:
    """Place the most constrained cycles first, using earliest start to break cost ties."""
    devices, choices = _schedule_choices(request)
    runs: list[ScheduledRun] = []
    for options in choices:
        for _, run in options:
            candidate = Schedule([*runs, run], device_ids=devices)
            if _valid_schedule(request, candidate, require_all=False):
                runs.append(run)
                break
        else:
            baseline = baseline_schedule(request)
            if _valid_schedule(request, baseline):
                return _optimization_result(request, baseline)
            raise ScheduleConflictError('Greedy could not find a valid schedule')
    return _optimization_result(request, Schedule(runs, device_ids=devices))


def optimize_exact_small(request: OptimizationRequest, *,
                         max_combinations: int = 10_000) -> OptimizationResult:
    """Find the lowest exact charge on the finite grid within the search budget."""
    if type(max_combinations) is not int or max_combinations < 1:
        raise ValidationError('Exact search limit must be a positive integer')
    devices, choices = _schedule_choices(request, max_combinations)
    best = None
    best_cost = None
    for combination in product(*choices):
        cost = sum(amount for amount, _ in combination)
        if best_cost is not None and cost >= best_cost:
            continue
        candidate = Schedule((run for _, run in combination), device_ids=devices)
        if _valid_schedule(request, candidate):
            best, best_cost = candidate, cost
    if best is None:
        raise ScheduleConflictError('No valid schedule in the allowed start windows')
    return _optimization_result(request, best)


@dataclass(frozen=True)
class ProfileMetrics:
    """Peak, mean power, peak/mean ratio and energy-weighted unit price."""

    peak_kw: float
    mean_power_kw: float
    unevenness: float | None
    mean_price: float | None


def peak_kw(profile: LoadProfile | None) -> float:
    """Return the observed peak in kW, or zero for an empty profile."""
    return max((power for _, power in profile), default=0.0) if profile is not None else 0.0


def mean_price(cost: CostBreakdown) -> float | None:
    """Return energy-weighted UAH/kWh before money rounding; zero energy gives None."""
    energy = sum(cost._raw_energy.values()) if cost._raw_energy is not None else cost.energy_kwh
    value = sum(cost._raw_cost.values()) if cost._raw_cost is not None else cost.total_cost
    return float(value / energy) if energy else None


def profile_metrics(profile: LoadProfile | None, tariff: Tariff) -> ProfileMetrics:
    """Return peak, mean power, peak/mean and weighted mean price."""
    count = len(profile) if profile is not None else 0
    mean = sum(power for _, power in profile) / count if count else 0.0
    peak = peak_kw(profile)
    return ProfileMetrics(peak, mean, peak / mean if mean else None,
                          mean_price(calculate_cost(profile, tariff)))


def compare_tariffs(profile: LoadProfile | None,
                    tariffs: Iterable[Tariff]) -> dict[str, CostBreakdown]:
    """Map unique tariff IDs to DTOs calculated by the same cost engine."""
    results = {}
    for tariff in tariffs:
        if tariff.tariff_id in results:
            raise ValueError('Tariff IDs must be unique')
        results[tariff.tariff_id] = calculate_cost(profile, tariff)
    return results


def compare_meter_tariffs(
    readings: Iterable[MeterReading], step_minutes: int, tariffs: Iterable[Tariff],
) -> dict[str, CostBreakdown]:
    """Compare tariffs over the same validated readings, including profiles with gaps."""
    if type(step_minutes) is not int or step_minutes <= 0:
        raise ValidationError('Step must be a positive integer')
    plans = tuple(tariffs)
    totals = compare_tariffs(None, plans)
    points = ((reading.timestamp, reading.power_kw) for reading in readings)
    step = Fraction(step_minutes, 60)
    chunk = list(islice(points, 2048))
    if not chunk:
        raise EnergyError('No data in the selected period')
    while chunk:
        for tariff in plans:
            tariff_id = tariff.tariff_id
            cost = _cost_for_intervals(chunk, tariff, step)
            totals[tariff_id] = merge_cost_breakdowns((totals[tariff_id], cost))
        chunk = list(islice(points, 2048))
    return totals


def merge_cost_breakdowns(parts: Iterable[CostBreakdown]) -> CostBreakdown:
    """Reduce exact totals of matching tariff snapshots in one pass, ignoring empty parts."""
    energy, costs, tariff_config = {}, {}, None
    for part in parts:
        if part._raw_energy is None or part._raw_cost is None:
            raise ValueError('Cannot merge rounded-only CostBreakdown values')
        if not part._raw_energy:
            continue
        if tariff_config is not None and part._tariff_config != tariff_config:
            raise ValueError('Cannot merge different tariff configurations')
        tariff_config = part._tariff_config
        for zone, value in part._raw_energy.items():
            energy[zone] = energy.get(zone, Fraction(0)) + value
        for zone, value in part._raw_cost.items():
            costs[zone] = costs.get(zone, Fraction(0)) + value
    return _breakdown(energy, costs, tariff_config)


@dataclass(frozen=True)
class Event:
    timestamp: datetime
    device_id: str
    event_type: str

def detect_events(
    profile: Iterable[tuple[datetime, float]],
    on_threshold: float,
    off_threshold: float,
    label: str = "device",
) -> tuple[Event, ...]:
    """Return threshold crossings with hysteresis, without a synthetic final off event."""
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not isfinite(value) for value in (on_threshold, off_threshold)):
        raise ValueError("Thresholds must be finite numbers")
    if on_threshold <= off_threshold:
        raise ValueError(
            f"Некоректні пороги: on_threshold ({on_threshold}) "
            f"має бути більшим за off_threshold ({off_threshold})"
        )

    events: list[Event] = []
    is_on = False

    for timestamp, power_kw in profile:
        if not is_on and power_kw >= on_threshold:
            is_on = True
            events.append(Event(timestamp=timestamp, device_id=label, event_type="on"))
        elif is_on and power_kw <= off_threshold:
            is_on = False
            events.append(Event(timestamp=timestamp, device_id=label, event_type="off"))

    return tuple(events)



@dataclass(frozen=True)
class DispatchPolicy:
    """Simple tariff-threshold dispatch rule (not optimal)."""

    charge_below_rate: float
    discharge_above_rate: float

    def __post_init__(self) -> None:
        for rate in (self.charge_below_rate, self.discharge_above_rate):
            if type(rate) not in (int, float) or not 0 <= rate < float('inf'):
                raise ValidationError('Dispatch thresholds must be finite nonnegative rates')
        if self.charge_below_rate >= self.discharge_above_rate:
            raise ValidationError('charge_below_rate must be less than discharge_above_rate')


@dataclass(frozen=True)
class BatteryResult:
    """Interval times, charge/discharge powers, grid energies, losses and SOC (N+1)."""

    soc_kwh: list[float]
    charge_kw: list[float]
    discharge_kw: list[float]
    timestamps: list[datetime]
    grid_import_kwh: list[float]
    grid_export_kwh: list[float]
    loss_kwh: list[float]


@dataclass(frozen=True)
class DispatchResult:
    """Battery output, total energy flows and costs, and cumulative net savings."""

    battery: BatteryResult
    flows: EnergyFlows
    cost_uah: float
    baseline_cost_uah: float
    net_savings_uah: float
    restoration_cost_uah: float
    cumulative_savings_uah: list[float]
    baseline_grid_import_kwh: float | None = None
    baseline_grid_export_kwh: float | None = None
    export_revenue_uah: float = 0.0
    baseline_export_revenue_uah: float = 0.0
    net_bill_uah: float | None = None


def simulate_battery(
    load: LoadProfile,
    tariff: Tariff,
    battery: BatterySpec | None,
    policy: DispatchPolicy | None,
    generation: LoadProfile | None = None,
    *,
    export_rate_uah_per_kwh: float = 0.0,
) -> DispatchResult:
    """Simulate metered import and export with optional battery dispatch and sale."""
    if (battery is None) != (policy is None):
        raise ValidationError('Battery and dispatch policy must be supplied together')
    if (type(export_rate_uah_per_kwh) not in (int, float)
            or not 0 <= export_rate_uah_per_kwh < float('inf')):
        raise ValidationError('Export rate must be finite and nonnegative')
    if generation is not None and (
        generation.resolution_minutes != load.resolution_minutes
        or generation.timestamps != load.timestamps
    ):
        raise ValidationError('Generation profile must match load grid')

    step = Fraction(load.resolution_minutes, 60)
    cap = Fraction(str(battery.capacity_kwh)) if battery else Fraction()
    initial_soc = Fraction(str(battery.initial_soc_kwh)) if battery else Fraction()
    soc = initial_soc
    eta_c = Fraction(str(battery.eta_charge)) if battery else Fraction(1)
    eta_d = Fraction(str(battery.eta_discharge)) if battery else Fraction(1)
    max_c = Fraction(str(battery.charge_kw)) if battery else Fraction()
    max_d = Fraction(str(battery.discharge_kw)) if battery else Fraction()

    charge_rate = Fraction(str(policy.charge_below_rate)) if policy else Fraction()
    discharge_rate = Fraction(str(policy.discharge_above_rate)) if policy else Fraction()
    sale_rate = Fraction(str(export_rate_uah_per_kwh))
    cheapest_rate = None
    soc_s = [float(soc)]
    chg_s, dis_s = [], []
    imports, exports, losses = [], [], []
    cumulative = []
    tot_ld = tot_gen = tot_imp = tot_exp = tot_chg = tot_dis = Fraction()
    baseline_import = base_cost = sim_cost = Fraction()
    baseline_export = Fraction()

    gen_power = generation.power_kw if generation is not None else repeat(0.0, len(load))
    for (ts, p_load), p_gen in zip(load, gen_power, strict=True):
        ld = Fraction(str(p_load))
        gen = Fraction(str(p_gen))
        rate = Fraction(str(tariff.rate_at(ts)))
        cheapest_rate = rate if cheapest_rate is None else min(cheapest_rate, rate)
        net_ld = max(Fraction(), ld - gen)
        chg = dis = Fraction()
        previous_soc = soc

        if rate <= charge_rate and soc < cap:
            chg = min(max_c, (cap - soc) / (eta_c * step))
            soc += chg * eta_c * step
        elif rate >= discharge_rate and soc > 0 and net_ld > 0:
            dis = min(max_d, net_ld, (soc * eta_d) / step)
            soc -= (dis / eta_d) * step

        balance = ld + chg - gen - dis
        imp, exp = max(Fraction(), balance), max(Fraction(), -balance)
        tot_ld, tot_gen = tot_ld + ld * step, tot_gen + gen * step
        tot_imp, tot_exp = tot_imp + imp * step, tot_exp + exp * step
        tot_chg, tot_dis = tot_chg + chg * step, tot_dis + dis * step
        baseline_import += net_ld * step
        baseline_export += max(Fraction(), gen - ld) * step
        base_cost += net_ld * step * rate
        sim_cost += imp * step * rate
        soc_s.append(float(soc))
        chg_s.append(float(chg))
        dis_s.append(float(dis))
        imports.append(float(imp * step))
        exports.append(float(exp * step))
        losses.append(float((chg - dis) * step - (soc - previous_soc)))
        cumulative.append(_money(base_cost - sim_cost + (tot_exp - baseline_export) * sale_rate))

    flows = EnergyFlows(
        load_kwh=float(tot_ld),
        generation_kwh=float(tot_gen),
        grid_import_kwh=float(tot_imp),
        grid_export_kwh=float(tot_exp),
        battery_charge_kwh=float(tot_chg),
        battery_discharge_kwh=float(tot_dis),
    )
    deficit = max(Fraction(), initial_soc - soc)
    restore = deficit / eta_c * (cheapest_rate or Fraction())
    revenue, baseline_revenue = tot_exp * sale_rate, baseline_export * sale_rate
    net_bill = sim_cost - revenue
    net_saved = _money(base_cost - baseline_revenue - net_bill - restore)
    if cumulative:
        cumulative[-1] = net_saved
    battery_result = BatteryResult(
        soc_s, chg_s, dis_s, list(load.timestamps), imports, exports, losses,
    )
    return DispatchResult(
        battery_result, flows, _money(sim_cost), _money(base_cost), net_saved, _money(restore),
        cumulative, baseline_grid_import_kwh=float(baseline_import),
        baseline_grid_export_kwh=float(baseline_export),
        export_revenue_uah=_money(revenue),
        baseline_export_revenue_uah=_money(baseline_revenue),
        net_bill_uah=_money(net_bill),
    )
