"""Display an EnergyHome report in a Tkinter window."""

from logging import getLogger
from pathlib import Path
from queue import SimpleQueue
from threading import Thread

from .cli import OPTIMIZERS, load_report, load_tariffs, optimization_status, optimize_scenario
from .domain import EnergyError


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


def _run_optimization(results: SimpleQueue[tuple[str, str]], scenario: str, method: str,
                      limit: str, **injected: object) -> None:
    """Send one optimization result or a named failure state to the window."""
    try:
        if not scenario:
            raise EnergyError('Виберіть файл сценарію (JSON).')
        limit_kw = float(limit) if limit.strip() else None
        result = ('Оптимізацію завершено', optimize_scenario(Path(scenario), method, limit_kw,
                                                             **injected))
    except Exception as error:
        getLogger(__name__).debug('Optimization failed', exc_info=True)
        result = (optimization_status(error), str(error))
    results.put(result)


def launch_app() -> None:
    """Open the report window on the main thread."""
    from tkinter import StringVar, TclError, Tk, filedialog, scrolledtext, ttk

    try:
        root = Tk()
    except TclError as error:
        raise EnergyError(f'Cannot open the GUI: {error}') from error

    root.title('EnergyHome — звіт про споживання')
    root.columnconfigure(1, weight=1)
    root.rowconfigure(5, weight=1)
    csv_path, config, start, end = (StringVar(root) for _ in range(4))

    def browse(field: StringVar, extension: str) -> None:
        selected = filedialog.askopenfilename(parent=root, filetypes=[(extension, f'*{extension}')])
        if selected:
            field.set(selected)

    fields = [('Вимірювання (CSV)', csv_path, '.csv'), ('Конфіг тарифів', config, '.json'),
              ('Від (ISO, включно)', start, ''), ('До (ISO, невключно)', end, '')]
    for row, (label, field, extension) in enumerate(fields):
        ttk.Label(root, text=label).grid(row=row, column=0, sticky='w', padx=8)
        ttk.Entry(root, textvariable=field, state='readonly' if field is config else 'normal').grid(
            row=row, column=1, sticky='ew', pady=3)
        if extension:
            ttk.Button(root, text='Огляд…', command=lambda f=field, e=extension: browse(f, e)).grid(
                row=row, column=2, padx=8)
    ttk.Button(root, text='Типовий', command=lambda: config.set('')).grid(row=1, column=3)
    ttk.Label(root, text='Тариф').grid(row=4, column=0, sticky='w', padx=8)
    tariff = ttk.Combobox(root, state='readonly')
    tariff.grid(row=4, column=1, sticky='w')
    output = scrolledtext.ScrolledText(root, wrap='word', state='disabled', width=78, height=23)
    output.grid(row=5, columnspan=4, sticky='nsew', padx=8, pady=8)
    results: SimpleQueue[tuple[str, str]] = SimpleQueue()

    def show(message: str, text: str) -> None:
        output.configure(state='normal')
        output.replace('1.0', 'end', f'{message}\n\n{text}')
        output.configure(state='disabled')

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
            show(*results.get_nowait())
            set_busy(False)

    def start_report() -> None:
        if tariff.get():
            set_busy(True)
            show('Завантаження звіту…', '')
            args = (results, csv_path.get(), tariff.get(), config.get(), start.get(), end.get())
            Thread(target=_run_report, args=args, daemon=True).start()
            root.after(50, show_result)

    submit = ttk.Button(root, text='Показати звіт', command=start_report)
    submit.grid(row=4, column=2, columnspan=2, pady=4)
    scenario, limit = StringVar(root), StringVar(root)
    for row, (label, field) in enumerate((('Сценарій (JSON)', scenario),
                                          ('Ліміт будинку, kW', limit)), start=6):
        ttk.Label(root, text=label).grid(row=row, column=0, sticky='w', padx=8)
        ttk.Entry(root, textvariable=field).grid(row=row, column=1, sticky='ew', pady=3)
    ttk.Button(root, text='Огляд…', command=lambda: browse(scenario, '.json')).grid(row=6, column=2)
    method = ttk.Combobox(root, state='readonly', values=tuple(OPTIMIZERS), width=8)
    method.grid(row=7, column=2)
    method.set('greedy')

    def start_optimization() -> None:
        set_busy(True)
        show('Оптимізація…', '')
        Thread(target=_run_optimization, daemon=True,
               args=(results, scenario.get(), method.get(), limit.get())).start()
        root.after(50, show_result)

    ttk.Button(root, text='Оптимізувати', command=start_optimization).grid(
        row=7, column=3, padx=8, pady=4)
    controls = [widget for widget in root.winfo_children()
                if isinstance(widget, (ttk.Entry, ttk.Combobox, ttk.Button))]
    config.trace_add('write', refresh_tariffs)
    refresh_tariffs()
    root.mainloop()
