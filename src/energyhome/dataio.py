import csv
import gzip
import io
import json
import os
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import islice
from math import fsum, isfinite
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile
from time import sleep
from typing import TextIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from energyhome.domain import (
    AllowedWindow, CyclicDevice, EnergyError, FixedDevice, House, LoadProfile, MeterDataError,
    MeterReading, OptimizationRequest, OptimizationResult, Schedule, TariffRegistry,
    ThermostaticDevice, ValidationError, tariffs_from_dict, tariffs_to_dict,
)


class DataImporterError(EnergyError):
    """Помилка імпорту або валідації вхідних даних джерела."""


@dataclass(frozen=True)
class SourceConfig:
    """Параметри CSV, колонок, одиниць і часової сітки джерела.

    Мітка часу збирається з `timestamp_columns` через пробіл; потужність
    з `power_column` множиться на коефіцієнт `power_unit` ('kW' або 'W').
    Значення з `missing_values` дають reject «Missing value».
    """

    delimiter: str = ","
    timestamp_format: str = "%Y-%m-%dT%H:%M:%S"
    timezone: str = "Europe/Kyiv"
    step_minutes: int = 15
    timestamp_columns: tuple[str, ...] = ("timestamp",)
    power_column: str = "power_kw"
    power_unit: str = "kW"
    missing_values: tuple[str, ...] = ("", "?", "NA")

    def validate(self) -> None:
        """Reject unsupported source options before opening or parsing the file."""
        if not isinstance(self.delimiter, str) or len(self.delimiter) != 1:
            raise DataImporterError('Delimiter must be a single character')
        if not isinstance(self.timestamp_format, str) or not self.timestamp_format:
            raise DataImporterError('Timestamp format must be a nonempty string')
        if not isinstance(self.timezone, str):
            raise DataImporterError('Source timezone must be an IANA name')
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise DataImporterError(f'Unknown source timezone: {self.timezone!r}') from error
        if type(self.step_minutes) is not int or self.step_minutes <= 0:
            raise DataImporterError('Step must be a positive integer')
        try:
            timedelta(minutes=self.step_minutes)
        except OverflowError as error:
            raise DataImporterError('Step exceeds the supported datetime range') from error
        if (not isinstance(self.timestamp_columns, tuple) or not self.timestamp_columns
                or any(not isinstance(c, str) or not c for c in self.timestamp_columns)):
            raise DataImporterError('Timestamp columns must be a nonempty tuple of column names')
        if not isinstance(self.power_column, str) or not self.power_column:
            raise DataImporterError('Power column must be a nonempty string')
        if not isinstance(self.power_unit, str) or self.power_unit not in _UNIT_TO_KW:
            raise DataImporterError(f'Невідома одиниця потужності: {self.power_unit}')
        if (not isinstance(self.missing_values, tuple)
                or any(not isinstance(v, str) for v in self.missing_values)):
            raise DataImporterError('Missing values must be a tuple of strings')


_UNIT_TO_KW = {"kW": 1.0, "W": 0.001}

UCI_HOUSEHOLD = SourceConfig(
    delimiter=";", timestamp_format="%d/%m/%Y %H:%M:%S",
    timezone="Europe/Paris", step_minutes=1,
    timestamp_columns=("Date", "Time"), power_column="Global_active_power",
)
"""Адаптер UCI Individual household electric power consumption (CC BY 4.0)."""


@dataclass(frozen=True)
class RejectRecord:
    """Номер рядка, причина та початкове значення проблемного запису."""

    line: int
    reason: str
    value: object


@dataclass
class QualityReport:
    """Журнал якості та стан перевірки, спільний для послідовних чанків."""

    rejects: list[RejectRecord] = field(default_factory=list)
    gaps: list[RejectRecord] = field(default_factory=list)
    last_timestamp: datetime | None = None
    line: int = 1


def clean_readings(
    readings: Iterable[MeterReading | RejectRecord], step_minutes: int = 15,
    mode: str = 'strict', report: QualityReport | None = None,
    *, allow_gaps: bool = False,
) -> Iterator[MeterReading]:
    """Перевіряє записи; allow_gaps дозволяє прогалини без накопичення їхнього журналу."""
    if mode not in ('strict', 'reject'):
        raise DataImporterError('Mode must be strict or reject')
    if mode == 'reject' and report is None:
        raise DataImporterError('Reject mode requires a QualityReport')
    if type(step_minutes) is not int or step_minutes <= 0:
        raise DataImporterError('Step must be a positive integer')
    report = report if report is not None else QualityReport()
    step = timedelta(minutes=step_minutes)
    for reading in readings:
        report.line += 1
        record = reading if isinstance(reading, RejectRecord) else None
        if record is None:
            try:
                point = LoadProfile([reading.timestamp], [reading.power_kw], step_minutes)
                timestamp = point.start_time()
                delta = timestamp - report.last_timestamp if report.last_timestamp else step
                if delta <= timedelta(0) or delta % step:
                    raise MeterDataError('Duplicate, out-of-order or off-grid timestamp')
            except MeterDataError as error:
                record = RejectRecord(report.line, str(error), reading)
        if record is not None:
            report.rejects.append(record)
            if mode == 'strict':
                raise DataImporterError(f'Рядок {record.line}: {record.reason}')
            continue
        if delta > step and not allow_gaps:
            gap = RejectRecord(report.line, 'Missing intervals',
                               (report.last_timestamp + step, timestamp))
            report.gaps.append(gap)
            if mode == 'strict':
                raise DataImporterError(f'Рядок {gap.line}: {gap.reason}')
        report.last_timestamp = timestamp
        yield MeterReading(timestamp, point.power_kw[0])


def validate_readings(
    readings: Iterable[MeterReading | RejectRecord], step_minutes: int = 15,
    report: QualityReport | None = None,
) -> QualityReport:
    """Переглядає весь ряд та повертає журнал без зупинки на поганому записі."""
    report = report if report is not None else QualityReport()
    for _ in clean_readings(readings, step_minutes, 'reject', report):
        pass
    return report


def parse_timestamp(value: str, fmt: str, tz_name: str) -> datetime:
    """Перетворює часову мітку джерела на datetime із часовим поясом UTC."""
    val_clean = value.strip()
    if 'T' in val_clean:
        try:
            explicit = datetime.fromisoformat(val_clean.replace('Z', '+00:00'))
            if explicit.utcoffset() is not None:
                return explicit.astimezone(UTC)
        except ValueError:
            pass
    try:
        dt = datetime.strptime(val_clean, fmt)
    except ValueError as err:
        raise ValueError(f"Некоректний формат дати '{val_clean}'") from err

    if dt.tzinfo is not None:
        return dt.astimezone(UTC)
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as err:
        raise ValueError(f"Невідома часова зона: '{tz_name}'") from err
    result = dt.replace(tzinfo=tz).astimezone(UTC)
    if result.astimezone(tz).replace(tzinfo=None) != dt:
        raise ValueError('Nonexistent local timestamp')
    return result


def iter_meter_csv(
    path: Path | str,
    source_config: SourceConfig | None = None,
    mode: str = 'strict',
    report: QualityReport | None = None,
    *, allow_gaps: bool = False, zip_member: str | None = None,
) -> Iterator[MeterReading]:
    """Читає CSV або вибраний ZIP-файл і перевіряє записи strict/reject."""
    cfg = source_config or SourceConfig()
    cfg.validate()
    if mode == 'reject' and report is None:
        raise DataImporterError('Reject mode requires a QualityReport')
    report = report if report is not None else QualityReport()
    rows = _iter_meter_rows(path, cfg, report, zip_member=zip_member)
    yield from clean_readings(rows, cfg.step_minutes, mode, report, allow_gaps=allow_gaps)


def _iter_meter_rows(
    path: Path | str,
    cfg: SourceConfig,
    report: QualityReport,
    *,
    zip_member: str | None = None,
) -> Iterator[MeterReading | RejectRecord]:
    """Читає сирі рядки, зберігаючи фізичні номери та помилки перетворення."""
    file_path = Path(path)
    if not file_path.is_file():
        raise DataImporterError(f"Файл не знайдено за шляхом: {file_path}")
    if cfg.power_unit not in _UNIT_TO_KW:
        raise DataImporterError(f"Невідома одиниця потужності: {cfg.power_unit}")
    columns = (*cfg.timestamp_columns, cfg.power_column)

    with _open_text_stream(file_path, zip_member=zip_member) as f:
        reader = csv.DictReader(f, delimiter=cfg.delimiter, strict=True)
        try:
            if reader.fieldnames is None:
                raise DataImporterError("Рядок 1: порожній заголовок CSV")
            if len(set(reader.fieldnames)) != len(reader.fieldnames):
                raise DataImporterError("Рядок 1: повторювані назви колонок")
            if any(name not in reader.fieldnames for name in columns):
                names = "/".join(columns)
                raise DataImporterError(f"Рядок 1: відсутні колонки {names}")
            for row in reader:
                report.line = reader.line_num - 1
                try:
                    if None in row or any(row.get(c) is None for c in columns):
                        raise ValueError("Missing field or extra CSV value")
                    values = [row[c].strip() for c in columns]
                    if any(v in cfg.missing_values for v in values):
                        raise ValueError("Missing value")
                    ts = parse_timestamp(
                        " ".join(values[:-1]),
                        cfg.timestamp_format,
                        cfg.timezone,
                    )
                    power = float(values[-1]) * _UNIT_TO_KW[cfg.power_unit]
                    reading = MeterReading(ts, power)
                except (ValueError, TypeError) as error:
                    reading = RejectRecord(reader.line_num, str(error), dict(row))
                yield reading
        except csv.Error as error:
            message = f"Рядок {reader.reader.line_num}: Invalid CSV: {error}"
            raise DataImporterError(message) from error


def read_chunks(
    path: Path | str, source_config: SourceConfig | None = None,
    chunk_size: int = 1000, year: int | None = None, *, zip_member: str | None = None,
) -> Iterator[list[tuple[int, MeterReading | RejectRecord]]]:
    """Ліниво читає CSV блоками до `chunk_size` пар (рядок, сирий запис).

    Наступний блок читається лише на запит; останній неповний блок
    повертається. Помилки структури файлу виникають при читанні їхнього блоку.
    Опційний year відбирає календарний рік джерела до поділу на чанки;
    роки джерела мають іти послідовно. Фізичні номери рядків зберігаються.
    Для ZIP з кількома файлами треба вказати `zip_member`.
    """
    if type(chunk_size) is not int or chunk_size <= 0:
        raise DataImporterError('Chunk size must be a positive integer')
    if year is not None and (type(year) is not int or not 1 <= year <= 9998):
        raise DataImporterError('Year must be an integer between 1 and 9998')
    position = QualityReport()
    cfg = source_config or SourceConfig()
    cfg.validate()
    rows = _iter_meter_rows(path, cfg, position, zip_member=zip_member)
    numbered = ((position.line + 1, row) for row in rows)
    if year is not None:
        numbered = _year_rows(numbered, cfg, year)
    while chunk := list(islice(numbered, chunk_size)):
        yield chunk


def _year_rows(rows: Iterable[tuple[int, MeterReading | RejectRecord]], cfg: SourceConfig,
               year: int) -> Iterator[tuple[int, MeterReading | RejectRecord]]:
    """Select a source-calendar year before chunk lookahead; input years must be ordered."""
    for line, item in rows:
        try:
            if isinstance(item, MeterReading):
                stamp = item.timestamp.astimezone(ZoneInfo(cfg.timezone))
            else:
                raw = ' '.join(item.value[column] for column in cfg.timestamp_columns)
                try:
                    stamp = datetime.fromisoformat(raw)
                except ValueError:
                    stamp = datetime.strptime(raw, cfg.timestamp_format)
                if stamp.tzinfo is not None:
                    stamp = stamp.astimezone(ZoneInfo(cfg.timezone))
        except (ValueError, TypeError, KeyError) as error:
            raise DataImporterError(f'Рядок {line}: cannot determine source year') from error
        if stamp.year > year:
            return
        if stamp.year == year:
            yield line, item


def iter_clean_readings(
    path: Path | str, report: QualityReport,
    source_config: SourceConfig | None = None, chunk_size: int = 1000,
    mode: str = 'reject', *, zip_member: str | None = None,
) -> Iterator[MeterReading]:
    """Потік очищених UTC-вимірювань (kW на початку інтервалу) з чанків.

    Стан останньої мітки, дублів і номерів рядків живе в `report`, тому
    результат і журнал не залежать від `chunk_size`.
    """
    cfg = source_config or SourceConfig()
    for chunk in read_chunks(path, cfg, chunk_size, zip_member=zip_member):
        yield from clean_readings(_numbered(chunk, report),
                                  cfg.step_minutes, mode, report)

def _numbered(
    chunk: list[tuple[int, MeterReading | RejectRecord]],
    report: QualityReport,
) -> Iterator[MeterReading | RejectRecord]:
    """Відновлює фізичний номер рядка в report перед перевіркою запису."""
    for line, item in chunk:
        report.line = line - 1
        yield item


def load_demo_profile(
    path: Path | str,
    source_config: SourceConfig | None = None,
) -> LoadProfile | None:
    """
    Завантажує та збирає LoadProfile.
    Порожній CSV повертає задокументований порожній профіль (None).
    """
    cfg = source_config or SourceConfig()
    readings = list(iter_meter_csv(path, cfg))
    if not readings:
        return None

    timestamps = [r.timestamp for r in readings]
    powers = [r.power_kw for r in readings]
    return LoadProfile(
        timestamps=timestamps,
        power_kw=powers,
        resolution_minutes=cfg.step_minutes,
    )


def generate_demo_consumption(
    seed: int = 0,
) -> tuple[LoadProfile, tuple[tuple[datetime, str, str], ...]]:
    """Повертає чотири години base + cycle + noise та точні мітки on/off."""
    if type(seed) is not int:
        raise DataImporterError('Seed must be an integer')
    rng = Random(seed)
    start = datetime(2026, 1, 15, tzinfo=UTC)
    period = (start, start + timedelta(hours=4))
    base = FixedDevice('base', 0.25).profile_for(period, 15)
    device = CyclicDevice('heater', 1.5, 60, start_minute=60)
    cycle = device.profile_for(period, 15)
    powers = [round(a + b + rng.uniform(-0.02, 0.02), 6)
              for a, b in zip(base.power_kw, cycle.power_kw)]
    labels = tuple((start + timedelta(minutes=minute), device.device_id, event)
                   for minute, event in ((device.start_minute, 'on'),
                                         (device.start_minute + device.cycle_minutes, 'off')))
    return LoadProfile(base.timestamps, powers, 15), labels


@dataclass(frozen=True)
class ConsumptionScenario:
    """Synthetic aggregate, component profiles and JSON-compatible provenance."""

    total: LoadProfile
    components: dict[str, LoadProfile]
    manifest: dict[str, object]


def generate_consumption_scenario(
    label: str = 'normal', *, seed: int = 0, days: int = 1, step_minutes: int = 15,
    start: datetime = datetime(2026, 1, 15, tzinfo=UTC), noise_kw: float = 0.02,
) -> ConsumptionScenario:
    """Repeat a day of domain device profiles on a UTC grid with bounded seeded noise."""
    levels = {'normal': 1.0, 'peak': 2.0, 'low-load': 0.2, 'empty': 1.0}
    if not isinstance(label, str) or label not in levels or type(seed) is not int:
        raise DataImporterError('Expected a known scenario label and an integer seed')
    if type(days) is not int or days < 0 or (days == 0 and label != 'empty'):
        raise DataImporterError('Days must be positive except for the empty scenario')
    if type(step_minutes) is not int or step_minutes < 1 or 60 % step_minutes:
        raise DataImporterError('Step must be a positive divisor of 60 minutes')
    if not isinstance(start, datetime) or start.utcoffset() is None:
        raise DataImporterError('Start must be a timezone-aware datetime')
    if label == 'empty':
        days = 0
    day = timedelta(days=1)
    try:
        if type(noise_kw) not in (int, float) or not isfinite(noise_kw) or noise_kw < 0:
            raise DataImporterError('Noise must be finite and non-negative')
        start = start.astimezone(UTC)
        end = start + days * day
    except OverflowError as error:
        raise DataImporterError('Scenario numeric or datetime range exceeded') from error

    count = (end - start) // timedelta(minutes=step_minutes)
    timestamps = [start + timedelta(minutes=i * step_minutes) for i in range(count)]
    level = levels[label]
    devices = (
        FixedDevice('base', 0.2 * level),
        FixedDevice('router', 0.1 * level),
        CyclicDevice('washer', 1.5 * level, 120, start_minute=19 * 60),
        ThermostaticDevice('boiler', 2.0 * level, duty_cycle=0.25, cycle_minutes=240),
    )
    components = {}
    for device in devices:
        powers = device.profile_for((start, start + day), step_minutes).power_kw if count else []
        components[device.device_id] = LoadProfile(timestamps, powers * days, step_minutes)

    rng = Random(seed)
    powers = [max(0.0, fsum(point) + noise_kw * rng.uniform(-1.0, 1.0))
              for point in zip(*(profile.power_kw for profile in components.values()))]
    manifest = {
        'schema_version': 1, 'source': 'synthetic', 'label': label, 'seed': seed,
        'timezone': 'UTC', 'step_minutes': step_minutes, 'power_unit': 'kW',
        'period': [start.isoformat(), end.isoformat()],
        'generation_params': {'days': days, 'noise_kw': noise_kw,
                              'devices': [device.to_dict() for device in devices]},
    }
    return ConsumptionScenario(LoadProfile(timestamps, powers, step_minutes), components, manifest)


def export_csv(path: Path | str, scenario: ConsumptionScenario) -> Path:
    """Write aggregate and component kW columns on the same UTC timestamp grid."""
    columns = ['timestamp', 'power_kw', *(f'{key}_kw' for key in scenario.components)]
    if len(columns) != len(set(columns)):
        raise DataImporterError('CSV column names must be unique')
    total = scenario.total
    if any(profile.timestamps != total.timestamps
           or profile.resolution_minutes != total.resolution_minutes
           for profile in scenario.components.values()):
        raise DataImporterError('Component profiles must share the aggregate timestamp grid')
    target = Path(path)
    temporary_path = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=target.parent,
                                prefix=f'.{target.name}.', suffix='.tmp', delete=False) as stream:
            temporary_path = Path(stream.name)
            writer = csv.writer(stream, lineterminator='\n')
            writer.writerow(columns)
            powers = [profile.power_kw for profile in scenario.components.values()]
            writer.writerows((stamp.isoformat(), *values) for stamp, *values in zip(
                total.timestamps, total.power_kw, *powers, strict=True))
        _replace_file(temporary_path, target)
    except (OSError, ValueError) as error:
        raise DataImporterError(f'Could not export consumption CSV {target}: {error}') from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return target


@dataclass(frozen=True)
class ResampledBucket:
    """Агрегований інтервал зі збереженням енергії та ознакою повноти покриття."""

    start_utc: datetime
    power_kw: float
    energy_kwh: float
    samples: int
    expected_samples: int
    complete: bool


@contextmanager
def _open_text_stream(file_path: Path, zip_member: str | None = None) -> Iterator[TextIO]:
    """Відкриває CSV, .gz або один файл із .zip як текстовий потік."""
    suffix = file_path.suffix.lower()
    if zip_member is not None and suffix != ".zip":
        raise DataImporterError("zip_member можна вказати лише для ZIP-архіву")
    try:
        if suffix == ".zip":
            with zipfile.ZipFile(file_path) as archive:
                members = [member for member in archive.infolist() if not member.is_dir()
                           and (zip_member is None or member.filename == zip_member)]
                if len(members) != 1:
                    raise DataImporterError(f"ZIP: очікувався один файл, знайдено {len(members)}")
                try:
                    raw = archive.open(members[0])
                except RuntimeError as error:
                    raise DataImporterError(f"Не вдалося відкрити файл у ZIP: {error}") from error
                with raw, io.TextIOWrapper(raw, encoding="utf-8", newline="") as stream:
                    yield stream
        else:
            opener = gzip.open if suffix == ".gz" else open
            with opener(file_path, mode="rt", encoding="utf-8", newline="") as stream:
                yield stream
    except (zipfile.BadZipFile, gzip.BadGzipFile, EOFError, zlib.error) as error:
        raise DataImporterError(f"Некоректний архів {file_path}: {error}") from error


def resample_readings(
    readings: Iterable[MeterReading],
    step_in_minutes: int = 15,
    step_out_minutes: int = 60,
    *,
    flush: bool = True,
    carry_state: dict[str, object] | None = None,
) -> Iterator[ResampledBucket]:
    """Розподіляє енергію інтервалу між усіма UTC-вікнами, які він покриває."""
    if type(step_out_minutes) is not int or step_out_minutes not in (15, 60):
        raise DataImporterError("step_out_minutes має бути 15 або 60")
    if type(step_in_minutes) is not int or step_in_minutes <= 0:
        raise DataImporterError("step_in_minutes має бути додатним цілим числом")
    if step_out_minutes % step_in_minutes != 0:
        raise DataImporterError("step_out_minutes має ділитися на step_in_minutes націло")

    expected = step_out_minutes // step_in_minutes
    input_step = timedelta(minutes=step_in_minutes)
    window = timedelta(minutes=step_out_minutes)

    state = carry_state if carry_state is not None else {}
    cur_start: datetime | None = state.get("bucket_start")
    energy_sum: float = float(state.get("energy_kwh", 0.0))
    samples: int = int(state.get("samples", 0))
    coverage = state.get("coverage", timedelta(0))
    previous_end = state.get("previous_end")

    def emit(bucket_start: datetime) -> ResampledBucket:
        return ResampledBucket(
            start_utc=bucket_start,
            power_kw=energy_sum * 60 / step_out_minutes,
            energy_kwh=energy_sum,
            samples=samples,
            expected_samples=expected,
            complete=coverage == window,
        )

    for reading in readings:
        stamp, power = reading.timestamp, reading.power_kw
        if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
            raise DataImporterError("Мітка вимірювання має містити часовий пояс")
        if (isinstance(power, bool) or not isinstance(power, (int, float))
                or not isfinite(power) or power < 0):
            raise DataImporterError("Потужність має бути скінченним невід'ємним числом")
        start = stamp.astimezone(UTC)
        if previous_end is not None and start < previous_end:
            raise DataImporterError("Інтервали вимірювань перекриваються або йдуть не за порядком")
        previous_end = start + input_step
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        bucket_start = midnight + (start - midnight) // window * window
        while start < previous_end:
            if bucket_start != cur_start:
                if cur_start is not None:
                    yield emit(cur_start)
                cur_start = bucket_start
                energy_sum, samples, coverage = 0.0, 0, timedelta(0)
            bucket_start += window
            end = min(previous_end, bucket_start)
            duration = end - start
            energy_sum += power * (duration.total_seconds() / 3600)
            samples += 1
            coverage += duration
            start = end

    if cur_start is not None:
        if flush:
            state.clear()
            yield emit(cur_start)
        else:
            state.update(bucket_start=cur_start, energy_kwh=energy_sum, samples=samples,
                         coverage=coverage, previous_end=previous_end)


def save_domain_json(path: Path | str, payload: dict[str, object]) -> Path:
    """Зберігає доменний словник (схема А) у JSON без повторної доменної валідації."""
    if not isinstance(payload, dict):
        raise DataImporterError("Очікується словник доменних даних")
    target = Path(path)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
                      newline="\n")
    return target


def load_domain_json(path: Path | str) -> dict[str, object]:
    """Завантажує доменний словник (схема А) з JSON без повторної доменної валідації."""
    target = Path(path)
    if not target.is_file():
        raise DataImporterError(f"JSON-файл не знайдено: {target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as err:
        raise DataImporterError(f"Некоректний JSON у {target}: {err}") from err
    if not isinstance(data, dict):
        raise DataImporterError("Кореневий елемент JSON має бути об'єктом (dict)")
    return data


def _replace_file(source: Path, target: Path) -> None:
    """Retry transient Windows sharing errors while the completed file is still staged."""
    for attempt in range(4):
        try:
            os.replace(source, target)
            return
        except PermissionError as error:
            if attempt == 3 or getattr(error, "winerror", None) not in {5, 32, 33}:
                raise
            sleep(0.01 * (attempt + 1))


def _atomic_write_json(path: Path | str, payload: dict[str, object]) -> Path:
    """Атомарно записує JSON-словник через тимчасовий файл без втрати попередніх даних."""
    if not isinstance(payload, dict):
        raise DataImporterError("Очікується словник доменних даних")
    target = Path(path)
    tmp_path = None
    try:
        content = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=f".{target.name}.",
            suffix=".tmp", delete=False,
        ) as temporary:
            tmp_path = Path(temporary.name)
            temporary.write(content)
        _replace_file(tmp_path, target)
    except (TypeError, ValueError, OSError) as err:
        raise DataImporterError(f"Помилка атомарного запису {target}: {err}") from err
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return target


@dataclass(frozen=True)
class SolarScenario:
    """Input files, period and rates for a saved solar analysis."""

    meter_csv: Path
    generation_csv: Path
    import_tariff: str
    sale_rate: float
    tariff_config: Path | None = None
    date_from: str | None = None
    date_to: str | None = None
    battery_house: Path | None = None
    charge_rate: float = 1.25
    discharge_rate: float = 2.50

    def __post_init__(self) -> None:
        rates = (self.sale_rate, self.charge_rate, self.discharge_rate)
        if any(type(rate) not in (int, float) or not 0 <= rate < float('inf') for rate in rates):
            raise ValidationError('Solar rates must be finite and nonnegative')
        if self.battery_house is not None and self.charge_rate >= self.discharge_rate:
            raise ValidationError('Battery charge rate must be lower than discharge rate')
        values = (self.import_tariff, self.date_from, self.date_to)
        if not self.import_tariff or any(value is not None and not isinstance(value, str)
                                         for value in values):
            raise ValidationError('Invalid solar tariff or period')

    @classmethod
    def from_dict(cls, data: dict[str, object], directory: Path) -> 'SolarScenario':
        """Resolve linked input files against the location of the saved scenario."""
        if not isinstance(data, dict):
            raise ValidationError('Solar settings must be an object')
        values = dict(data)
        for key in ('meter_csv', 'generation_csv', 'tariff_config', 'battery_house'):
            value = values.get(key)
            if value is None and key in ('tariff_config', 'battery_house'):
                continue
            if not isinstance(value, str) or not value.strip():
                raise ValidationError(f'Invalid solar file path: {key}')
            values[key] = (directory / value).resolve()
        return cls(**values)

    def to_dict(self, directory: Path) -> dict[str, object]:
        """Save portable relative file paths when the paths share a drive."""
        values = dict(vars(self))
        for key in ('meter_csv', 'generation_csv', 'tariff_config', 'battery_house'):
            value = values[key]
            if value is not None:
                try:
                    values[key] = Path(os.path.relpath(value, directory)).as_posix()
                except ValueError:
                    values[key] = str(value.resolve())
        return values


@dataclass(frozen=True)
class ScenarioDocument:
    """Optimization request, original tariff registry and optional solar analysis."""

    request: OptimizationRequest
    tariffs: TariffRegistry
    description: object = None
    solar: SolarScenario | None = None


def load_scenario_document(path: Path | str) -> ScenarioDocument:
    """Read a v1 scenario and retain its tariff metadata and linked solar inputs."""
    data = load_domain_json(path)
    req = {"schema_version", "house", "tariff_id", "tariffs", "period", "step_minutes"}
    version = data.get("schema_version")
    if (type(version) is not int or version != 1 or not req.issubset(data.keys())
            or not set(data.keys()).issubset(req | {"windows", "description", "solar_analysis"})):
        raise DataImporterError("Некоректна версія схеми або набір полів сценарію")
    raw_windows = data.get("windows", {})
    if not isinstance(raw_windows, dict):
        raise DataImporterError("Поле windows має бути об'єктом (dict)")
    try:
        house = House.from_dict(data["house"])
        tariffs = tariffs_from_dict(data["tariffs"])
        tariff = tariffs[data["tariff_id"]]
        period = data["period"]
        if not isinstance(period, list) or len(period) != 2:
            raise DataImporterError("Поле period має містити список [start, end]")
        start, end = (datetime.fromisoformat(x) for x in period)
        step = data["step_minutes"]
        windows = {device_id: AllowedWindow(**bounds) for device_id, bounds in raw_windows.items()}
        request = OptimizationRequest(house, tariff, (start, end), step, windows=windows)
        solar = (SolarScenario.from_dict(data["solar_analysis"], Path(path).resolve().parent)
                 if "solar_analysis" in data else None)
        return ScenarioDocument(request, tariffs, data.get("description"), solar)
    except (ValidationError, KeyError, ValueError, TypeError) as err:
        raise DataImporterError(f"Помилка валідації сценарію: {err}") from err


def load_scenario(path: Path | str) -> OptimizationRequest:
    """Read the optimization request from a v1 scenario."""
    return load_scenario_document(path).request


def save_schedule(
    path: Path | str, schedule: Schedule, *, timezone_name: str = "UTC",
    device_ids: Iterable[str] | None = None,
) -> Path:
    """Атомарно зберігає розклад у JSON із зазначенням одиниць і часової зони."""
    payload = schedule.to_dict(device_ids=device_ids)
    payload["units"] = {"duration": "minutes", "timezone": timezone_name}
    return _atomic_write_json(path, payload)


def save_scenario(path: Path | str, request: OptimizationRequest | ScenarioDocument) -> Path:
    """Save a v1 scenario and preserve any registry, description and solar inputs."""
    document = request if isinstance(request, ScenarioDocument) else None
    if document is not None:
        request = document.request
    tariff_id = request.tariff.tariff_id
    tariffs = (TariffRegistry(dict(document.tariffs) | {tariff_id: request.tariff},
                             synthetic=document.tariffs.synthetic, schema=document.tariffs.schema)
               if document else {tariff_id: request.tariff})
    payload = {
        "schema_version": 1, "house": request.house.to_dict(), "tariff_id": tariff_id,
        "tariffs": tariffs_to_dict(tariffs),
        "period": [boundary.isoformat() for boundary in request.period],
        "step_minutes": request.step_minutes,
        "windows": {key: {"earliest_minute": window.earliest_minute,
                          "latest_minute": window.latest_minute}
                    for key, window in request.windows.items()},
    }
    if document and document.description is not None:
        payload["description"] = document.description
    if document and document.solar is not None:
        payload["solar_analysis"] = document.solar.to_dict(Path(path).resolve().parent)
    return _atomic_write_json(path, payload)


def save_results(
    path: Path | str, result: OptimizationResult, *, timezone_name: str = "UTC",
) -> Path:
    """Атомарно зберігає початковий і оптимізований розклади та економію у JSON."""
    s = result.savings
    return _atomic_write_json(path, {
        "schema_version": 1,
        "type": "optimization_result",
        "timezone": timezone_name,
        "units": {"power": "kW", "energy": "kWh", "currency": "UAH", "duration": "minutes"},
        "schedule": result.schedule.to_dict(),
        "baseline_schedule": (result.baseline_schedule.to_dict()
                              if result.baseline_schedule is not None else None),
        "savings": {
            "baseline_cost_uah": s.baseline_cost_uah,
            "optimized_cost_uah": s.optimized_cost_uah,
            "savings_uah": s.savings_uah,
            "savings_percent": s.savings_percent,
            "baseline_energy_kwh": s.baseline_energy_kwh,
            "optimized_energy_kwh": s.optimized_energy_kwh,
            "moved_runs": [
                {"device_id": before.device_id, "duration": before.duration,
                 "before": before.start.isoformat(), "after": after.start.isoformat()}
                for before, after in s.moved_runs
            ],
        },
    })
