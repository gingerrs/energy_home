"""Display an EnergyHome report in a Tkinter window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from logging import getLogger
from pathlib import Path
from queue import SimpleQueue
from threading import Thread

from .analytics import plot_optimized_profile
from .bonuses import BonusReport, MeterSelection, forecast_report, solar_report, tariff_report
from .cli import (
    OPTIMIZERS, load_report, load_tariffs, optimization_report, optimization_status,
    optimize_scenario, with_power_limit,
)
from .dataio import ScenarioDocument, SolarScenario, load_scenario_document, save_scenario
from .domain import EnergyError, OptimizationRequest


ViewResult = tuple[str, str] | tuple[str, str, BonusReport]


def _run_report(results: SimpleQueue[tuple[str, str]], csv_path: str, tariff_id: str,
                config: str, start: str, end: str) -> None:
    """Send one report or error to the window."""
    try:
        report = load_report(Path(csv_path), tariff_id, Path(config) if config else None,
                             start.strip() or None, end.strip() or None)
        result = ('Звіт готовий', report)
    except Exception as error:
        getLogger(__name__).debug('Report generation failed', exc_info=True)
        result = ('Помилка', str(error) if csv_path else 'Виберіть файл вимірювань (CSV).')
    results.put(result)


def _run_optimization(results: SimpleQueue[ViewResult], scenario: str, method: str,
                      limit: str, *, request: OptimizationRequest | None = None,
                      **injected: object) -> None:
    """Send one optimization result or a named failure state to the window."""
    try:
        if not scenario:
            raise EnergyError('Виберіть файл сценарію (JSON).')
        limit_kw = float(limit) if limit.strip() else None
        if request is None:
            text = optimize_scenario(Path(scenario), method, limit_kw, **injected)
            result = ('Оптимізацію завершено', text)
        else:
            text, before, after = optimization_report(request, method)
            title = f'Тариф сценарію: {request.tariff.name}'
            plot = plot_optimized_profile(before, after, request.tariff)
            report = BonusReport(f'{title}\n{text}', plot)
            result = ('Оптимізацію завершено', report.text, report)
    except Exception as error:
        getLogger(__name__).debug('Optimization failed', exc_info=True)
        result = (optimization_status(error), str(error))
    results.put(result)


def _run_view(results: SimpleQueue[ViewResult], status: str, action: Callable[[], BonusReport]
              ) -> None:
    """Return a plotted report or a visible error from a background job."""
    try:
        report = action()
        results.put((status, report.text, report))
    except Exception as error:
        getLogger(__name__).debug('View failed', exc_info=True)
        results.put(('Помилка', str(error)))


def launch_app() -> None:
    """Open the report window on the main thread."""
    from tkinter import PanedWindow, StringVar, TclError, Text, Tk, filedialog, ttk

    from .ui_dialogs import ask_solar_settings, edit_scenario

    try:
        root = Tk()
    except TclError as error:
        raise EnergyError(f'Cannot open the GUI: {error}') from error

    root.title('EnergyHome — звіт про споживання')
    root.minsize(760, 500)
    root.geometry(f'{min(1100, root.winfo_screenwidth() - 40)}x'
                  f'{min(740, root.winfo_screenheight() - 80)}')
    root.columnconfigure(0, weight=1)
    root.rowconfigure(2, weight=1)

    inputs = ttk.Frame(root, padding=(12, 8, 12, 0))
    inputs.grid(row=0, column=0, sticky='ew')
    measurements = ttk.LabelFrame(inputs, text='Вимірювання', padding=8)
    schedule = ttk.LabelFrame(inputs, text='Оптимізація', padding=8)
    for column, section in enumerate((measurements, schedule)):
        inputs.columnconfigure(column, weight=1, uniform='inputs')
        section.grid(row=0, column=column, sticky='nsew',
                     padx=(0, 6) if column == 0 else (6, 0))
        section.columnconfigure(1, weight=1)

    actions = ttk.Frame(root, padding=(9, 8))
    actions.grid(row=1, column=0, sticky='ew')

    results_panel = ttk.Frame(root, padding=(12, 0, 12, 12))
    results_panel.grid(row=2, column=0, sticky='nsew')

    split = PanedWindow(results_panel, orient='horizontal', sashwidth=9, showhandle=True,
                        opaqueresize=False, borderwidth=0, background=root.cget('background'))
    split.pack(fill='both', expand=True)
    report_width = 285
    report_panel = ttk.Frame(split)
    split.add(report_panel, width=report_width, minsize=200, stretch='always')
    report_panel.rowconfigure(0, weight=1)
    report_panel.columnconfigure(0, weight=1)
    output = Text(report_panel, wrap='word', state='disabled', width=30, height=8)
    output.grid(row=0, column=0, sticky='nsew')
    scrollbar = ttk.Scrollbar(report_panel, orient='vertical', command=output.yview)
    scrollbar.grid(row=0, column=1, sticky='ns')
    output.configure(yscrollcommand=scrollbar.set)

    chart_panel = ttk.Frame(split)
    chart_panel.rowconfigure(0, weight=1)
    chart_panel.columnconfigure(0, weight=1)
    chart_panel.grid_propagate(False)
    csv_path, config, start, end = (StringVar(root) for _ in range(4))

    def browse(field: StringVar, extension: str) -> None:
        selected = filedialog.askopenfilename(parent=root, filetypes=[(extension, f'*{extension}')])
        if selected:
            field.set(selected)

    fields = [('Файл CSV', csv_path, '.csv', 2), ('Конфіг тарифів', config, '.json', 1),
              ('Від (ISO)', start, '', 3), ('До (ISO, невкл.)', end, '', 3)]
    for row, (label, field, extension, span) in enumerate(fields):
        ttk.Label(measurements, text=label).grid(row=row, column=0, sticky='w', padx=(0, 8))
        ttk.Entry(measurements, textvariable=field, width=15,
                  state='readonly' if field is config else 'normal').grid(
                      row=row, column=1, columnspan=span, sticky='ew', pady=3)
        if extension:
            ttk.Button(measurements, text='Огляд…',
                       command=lambda f=field, e=extension: browse(f, e)).grid(
                           row=row, column=3, sticky='ew', padx=(6, 0), pady=3)
    ttk.Button(measurements, text='Типовий', command=lambda: config.set('')).grid(
        row=1, column=2, sticky='ew', padx=(6, 0), pady=3)
    ttk.Label(measurements, text='Тариф').grid(
        row=4, column=0, sticky='w', padx=(0, 8))
    tariff = ttk.Combobox(measurements, state='readonly', width=12)
    tariff.grid(row=4, column=1, columnspan=2, sticky='ew', pady=3)
    results: SimpleQueue[ViewResult] = SimpleQueue()
    canvas = None

    def clear_canvas() -> None:
        nonlocal canvas
        if canvas is not None:
            canvas.figure.set_canvas(None)
            widget = canvas.get_tk_widget()
            if widget.winfo_exists():
                widget.destroy()
            canvas = None

    def window_destroyed(event) -> None:
        if event.widget is root:
            clear_canvas()

    def show(message: str, text: str, view: BonusReport | None = None) -> None:
        nonlocal canvas, report_width
        output.configure(state='normal')
        output.replace('1.0', 'end', f'{message}\n\n{text}')
        output.configure(state='disabled')
        clear_canvas()
        chart_visible = len(split.panes()) == 2
        if view is None or view.figure is None:
            if chart_visible:
                report_width = report_panel.winfo_width()
                split.forget(chart_panel)
                split.paneconfigure(report_panel, stretch='always')
            return
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

        if not chart_visible:
            split.paneconfigure(report_panel, width=report_width, stretch='never')
            split.add(chart_panel, minsize=280, stretch='always')
        view.figure.set_layout_engine('constrained')
        canvas = FigureCanvasTkAgg(view.figure, master=chart_panel)
        canvas.get_tk_widget().grid(row=0, column=0, sticky='nsew')
        canvas.draw_idle()

    def refresh_tariffs(*_args: str) -> None:
        show('Виберіть файл і тариф', '')
        try:
            choices = tuple(load_tariffs(Path(config.get()) if config.get() else None))
        except (EnergyError, OSError, ValueError) as error:
            choices = ()
            show('Помилка конфігурації', str(error))
        tariff.configure(values=choices)
        tariff.set(choices[0] if choices else '')

    def set_busy(busy: bool) -> None:
        state = 'disabled' if busy else '!disabled'
        for control in controls:
            control.state([state])

    def show_result() -> None:
        if results.empty():
            root.after(50, show_result)
        else:
            try:
                show(*results.get_nowait())
            finally:
                set_busy(False)

    def start_report() -> None:
        if tariff.get():
            set_busy(True)
            show('Завантаження звіту…', '')
            args = (results, csv_path.get(), tariff.get(), config.get(), start.get(), end.get())
            Thread(target=_run_report, args=args, daemon=True).start()
            root.after(50, show_result)

    def start_view(status: str, action: Callable[[], BonusReport]) -> None:
        set_busy(True)
        show('Обчислення…', '')
        Thread(target=_run_view, args=(results, status, action), daemon=True).start()
        root.after(50, show_result)

    ttk.Button(measurements, text='Показати звіт', command=start_report).grid(
        row=4, column=3, sticky='ew', padx=(6, 0), pady=3)
    scenario, limit = StringVar(root), StringVar(root)
    for row, (label, field) in enumerate((('Сценарій JSON', scenario), ('Ліміт, кВт', limit))):
        ttk.Label(schedule, text=label).grid(row=row, column=0, sticky='w', padx=(0, 8))
        ttk.Entry(schedule, textvariable=field, width=15).grid(
            row=row, column=1, columnspan=2 if row == 0 else 3, sticky='ew', pady=3)
    ttk.Button(schedule, text='Огляд…', command=lambda: browse(scenario, '.json')).grid(
        row=0, column=3, sticky='ew', padx=(6, 0), pady=3)
    ttk.Label(schedule, text='Метод').grid(row=2, column=0, sticky='w', padx=(0, 8))
    method = ttk.Combobox(schedule, state='readonly', values=tuple(OPTIMIZERS), width=8)
    method.grid(row=2, column=1, columnspan=3, sticky='ew', pady=3)
    method.set('greedy')

    edited: tuple[str, OptimizationRequest] | None = None
    solar_settings: SolarScenario | None = None

    def current_document() -> ScenarioDocument:
        path = scenario.get()
        if not path:
            raise EnergyError('Виберіть файл сценарію (JSON).')
        document = load_scenario_document(path)
        request = edited[1] if edited is not None and edited[0] == path else document.request
        return replace(document, request=request, solar=solar_settings)

    def apply_limit(document: ScenarioDocument) -> OptimizationRequest:
        limit_kw = float(limit.get()) if limit.get().strip() else None
        return with_power_limit(document.request, limit_kw)

    def start_optimization() -> None:
        try:
            request = apply_limit(current_document())
        except (EnergyError, OSError, ValueError) as error:
            show(optimization_status(error), str(error))
            return
        set_busy(True)
        show('Оптимізація…', '')
        Thread(target=_run_optimization, args=(results, scenario.get(), method.get(), ''),
               kwargs={'request': request}, daemon=True).start()
        root.after(50, show_result)

    def scenario_settings() -> None:
        nonlocal edited
        try:
            document = current_document()
            available = load_tariffs(Path(config.get()) if config.get() else None) | document.tariffs
        except (EnergyError, OSError, ValueError) as error:
            show('Помилка сценарію', str(error))
            return
        revised = edit_scenario(root, document.request, available)
        if revised is not None:
            edited = (scenario.get(), revised)
            show('Параметри застосовано', f'Тариф оптимізації: {revised.tariff.name}')

    def save_selected_scenario() -> None:
        try:
            document = current_document()
            document = replace(document, request=apply_limit(document))
            path = filedialog.asksaveasfilename(
                parent=root, defaultextension='.json', filetypes=[('JSON', '*.json')],
            )
            if path:
                save_scenario(path, document)
                scenario.set(path)
                limit.set('')
                show('Сценарій збережено', path)
        except (EnergyError, OSError, ValueError) as error:
            show('Помилка збереження', str(error))

    def open_demo() -> None:
        csv_path.set('data/demo/w7/historical-hourly.csv')
        scenario.set('config/scenarios/known_savings.json')
        for field in (start, end, config, limit):
            field.set('')
        tariff.set('two_zone' if 'two_zone' in tariff['values'] else tariff.get())
        method.set('greedy')
        show('Демо завантажено', 'Сценарій із пральною машиною та погодинні вимірювання.')

    def meter_selection() -> MeterSelection:
        return MeterSelection(
            Path(csv_path.get()), Path(config.get()) if config.get() else None,
            start.get().strip() or None, end.get().strip() or None,
        )

    def start_bonus(name: str, report: Callable[[MeterSelection], BonusReport]) -> None:
        if not csv_path.get().strip():
            show('Помилка', 'Виберіть файл вимірювань (CSV).')
            return
        selection = meter_selection()
        start_view(name, lambda: report(selection))

    def start_solar() -> None:
        nonlocal solar_settings
        tariff_id = tariff.get()
        if not tariff_id or not csv_path.get().strip():
            show('Помилка', 'Виберіть файл вимірювань і тариф імпорту.')
            return
        settings = ask_solar_settings(root, Path('data/demo/w7/solar-hourly.csv'), solar_settings)
        if settings is not None:
            solar, sale_rate, house, policy = settings
            selection = meter_selection()
            rates = ({'charge_rate': policy.charge_below_rate,
                      'discharge_rate': policy.discharge_above_rate} if policy else {})
            solar_settings = SolarScenario(
                selection.csv, solar, tariff_id, sale_rate, selection.configuration,
                selection.start, selection.end, house, **rates,
            )
            start_view('Сонячна генерація', lambda: solar_report(
                selection, solar, tariff_id, sale_rate, house, policy,
            ))

    def reset_scenario(*_args: str) -> None:
        nonlocal edited, solar_settings
        edited = None
        solar_settings = None
        limit.set('')
        try:
            path = Path(scenario.get())
            if path.is_file():
                solar_settings = load_scenario_document(path).solar
        except (EnergyError, OSError, ValueError):
            return
        if solar_settings is not None:
            csv_path.set(str(solar_settings.meter_csv))
            config.set(str(solar_settings.tariff_config) if solar_settings.tariff_config else '')
            start.set(solar_settings.date_from or '')
            end.set(solar_settings.date_to or '')
            tariff.set(solar_settings.import_tariff)

    ttk.Button(schedule, text='Оптимізувати', command=start_optimization).grid(
        row=4, column=0, columnspan=4, sticky='ew', pady=3)
    scenario_actions = ttk.Frame(schedule)
    scenario_actions.grid(row=3, column=0, columnspan=4, sticky='ew', pady=3)
    for column in (0, 1):
        scenario_actions.columnconfigure(column, weight=1, uniform='scenario_actions')
    ttk.Button(scenario_actions, text='Прилади й тариф', command=scenario_settings).grid(
        row=0, column=0, sticky='ew', padx=(0, 3))
    ttk.Button(scenario_actions, text='Зберегти сценарій', command=save_selected_scenario).grid(
        row=0, column=1, sticky='ew', padx=(3, 0))
    shortcuts = (
        ('Відкрити демо', open_demo),
        ('Порівняти тарифи', lambda: start_bonus('Порівняння тарифів', tariff_report)),
        ('Сонячна енергія', start_solar),
        ('Прогноз на добу', lambda: start_bonus('Прогноз на добу', forecast_report)),
    )
    for column, (label, action) in enumerate(shortcuts):
        actions.columnconfigure(column, weight=1, uniform='shortcuts')
        ttk.Button(actions, text=label, command=action).grid(
            row=0, column=column, sticky='ew', padx=3)
    controls = [widget for panel in (measurements, schedule, scenario_actions, actions)
                for widget in panel.winfo_children()
                if isinstance(widget, (ttk.Entry, ttk.Combobox, ttk.Button))]
    config.trace_add('write', refresh_tariffs)
    scenario.trace_add('write', reset_scenario)
    root.bind('<Destroy>', window_destroyed, add='+')
    refresh_tariffs()
    root.mainloop()
