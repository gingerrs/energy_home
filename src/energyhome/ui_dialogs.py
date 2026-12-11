"""Tkinter dialogs for solar inputs and optimization scenario settings."""

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tkinter import Misc, StringVar, Toplevel, filedialog, ttk

from .core import DispatchPolicy
from .dataio import SolarScenario
from .domain import AllowedWindow, CyclicDevice, EnergyError, OptimizationRequest, Tariff


def ask_solar_settings(
    parent: Misc, solar_default: Path, previous: SolarScenario | None = None,
) -> tuple[Path, float, Path | None, DispatchPolicy | None] | None:
    """Ask for generation input, the sale rate and optional battery settings."""
    dialog = Toplevel(parent)
    dialog.title('Сонячна генерація та продаж надлишку')
    dialog.transient(parent)
    dialog.columnconfigure(1, weight=1)
    initial = str(previous.generation_csv) if previous else (
        str(solar_default) if solar_default.is_file() else ''
    )
    battery = str(previous.battery_house) if previous and previous.battery_house else ''
    fields = (
        ('Генерація (CSV)', initial, '.csv'),
        ('Будинок із батареєю (необов’язково)', battery, '.json'),
        ('Ставка продажу, UAH/kWh', str(previous.sale_rate) if previous else '0', ''),
        ('Заряд за тарифу до, UAH/kWh', str(previous.charge_rate) if previous else '1.25', ''),
        ('Розряд за тарифу від, UAH/kWh', str(previous.discharge_rate) if previous else '2.50', ''),
    )
    values = [StringVar(dialog, value=value) for _, value, _ in fields]

    def browse(field: StringVar, extension: str) -> None:
        selected = filedialog.askopenfilename(
            parent=dialog, filetypes=[(extension, f'*{extension}')],
        )
        if selected:
            field.set(selected)

    for row, ((label, _, extension), field) in enumerate(zip(fields, values)):
        ttk.Label(dialog, text=label).grid(row=row, column=0, padx=8, pady=3, sticky='w')
        ttk.Entry(dialog, textvariable=field, width=35).grid(row=row, column=1, sticky='ew')
        if extension:
            ttk.Button(dialog, text='Огляд…', command=lambda f=field, e=extension: browse(f, e)
                       ).grid(row=row, column=2, padx=8)
    error = StringVar(dialog)
    ttk.Label(dialog, textvariable=error, wraplength=480).grid(row=5, columnspan=3)
    result = None

    def submit() -> None:
        nonlocal result
        solar, house, sale, charge, discharge = (field.get().strip() for field in values)
        try:
            if not solar:
                raise ValueError('Виберіть файл сонячної генерації.')
            rate = float(sale)
            if not 0 <= rate < float('inf'):
                raise ValueError('Ставка продажу має бути скінченною та невід’ємною.')
            policy = DispatchPolicy(float(charge), float(discharge)) if house else None
            result = (Path(solar), rate, Path(house) if house else None, policy)
        except (EnergyError, ValueError) as exc:
            error.set(str(exc))
            return
        dialog.destroy()

    ttk.Button(dialog, text='Розрахувати', command=submit).grid(row=6, columnspan=3, pady=8)
    dialog.grab_set()
    parent.wait_window(dialog)
    return result


def edit_scenario(parent: Misc, request: OptimizationRequest,
                  tariffs: dict[str, Tariff]) -> OptimizationRequest | None:
    """Show the selected devices and edit the tariff and cycle windows."""
    dialog = Toplevel(parent)
    dialog.title('Прилади, тариф і вікна запуску')
    dialog.transient(parent)
    original = f'Поточний: {request.tariff.tariff_id} ({request.tariff.name})'
    ttk.Label(dialog, text='Тариф оптимізації').grid(row=0, column=0, sticky='w', padx=8)
    tariff = ttk.Combobox(dialog, values=(original, *tariffs), state='readonly', width=35)
    tariff.set(original)
    tariff.grid(row=0, column=1, columnspan=2, sticky='ew', padx=8, pady=6)

    period = [StringVar(dialog, value=stamp.isoformat()) for stamp in request.period]
    for row, (label, field) in enumerate(zip(('Від (ISO)', 'До (ISO)'), period), 1):
        ttk.Label(dialog, text=label).grid(row=row, column=0, padx=8, sticky='w')
        ttk.Entry(dialog, textvariable=field).grid(
            row=row, column=1, columnspan=2, padx=8, pady=3, sticky='ew',
        )
    for column, heading in enumerate(('Прилад і потужність', 'Старт від, хв', 'Старт до, хв')):
        ttk.Label(dialog, text=heading).grid(row=3, column=column, sticky='w', padx=8)

    fields: dict[str, tuple[StringVar, StringVar]] = {}
    for row, device in enumerate(request.house.devices, 4):
        ttk.Label(dialog, text=f'{device.device_id} · {device.power_kw:g} kW').grid(
            row=row, column=0, sticky='w', padx=8, pady=3,
        )
        if isinstance(device, CyclicDevice):
            window = request.windows.get(device.device_id)
            bounds = (window.earliest_minute, window.latest_minute) if window else ('', '')
            values = (StringVar(dialog, value=str(bounds[0])),
                      StringVar(dialog, value=str(bounds[1])))
            fields[device.device_id] = values
            for column, value in enumerate(values, 1):
                ttk.Entry(dialog, width=10, textvariable=value).grid(
                    row=row, column=column, padx=8, pady=3,
                )

    footer = len(request.house.devices) + 4
    ttk.Label(dialog, text='Хвилини від початку періоду. Два порожні поля знімають обмеження.'
              ).grid(row=footer, columnspan=3, padx=8, pady=(6, 0))
    error = StringVar(dialog)
    ttk.Label(dialog, textvariable=error, wraplength=460).grid(row=footer + 1, columnspan=3)
    result = None

    def submit() -> None:
        nonlocal result
        windows = {}
        try:
            for key, (start, end) in fields.items():
                earliest, latest = start.get().strip(), end.get().strip()
                if not earliest and not latest:
                    continue
                if not earliest.isdecimal() or not latest.isdecimal():
                    raise ValueError(f'{key}: введіть дві цілі невід’ємні межі.')
                windows[key] = AllowedWindow(int(earliest), int(latest))
            selected = request.tariff if tariff.get() == original else tariffs[tariff.get()]
            start, end = (datetime.fromisoformat(field.get().strip()) for field in period)
            result = replace(request, tariff=selected, windows=windows, period=(start, end))
        except (EnergyError, ValueError) as exc:
            error.set(str(exc))
            return
        dialog.destroy()

    ttk.Button(dialog, text='Застосувати', command=submit).grid(
        row=footer + 2, columnspan=3, pady=8,
    )
    dialog.grab_set()
    parent.wait_window(dialog)
    return result
