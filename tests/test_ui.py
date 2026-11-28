"""Check the report controller without opening a desktop window."""

import subprocess
import sys
import unittest
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
from unittest.mock import patch

from energyhome import cli, ui

ROOT = Path(__file__).resolve().parents[1]
CSV = ROOT / 'data/demo/meter_15min.csv'
CONFIG = ROOT / 'config/tariffs.json'


class TestReportController(unittest.TestCase):
    def setUp(self) -> None:
        self.results: SimpleQueue[tuple[str, str]] = SimpleQueue()

    def run_report(self, csv: Path | str = CSV, tariff: str = 'single',
                   config: Path = CONFIG, start: str = '', end: str = '') -> tuple[str, str]:
        ui._run_report(self.results, str(csv), tariff, str(config), start, end)
        result = self.results.get_nowait()
        self.assertTrue(self.results.empty())
        return result

    def test_report_matches_demo_control(self) -> None:
        status, report = self.run_report()
        self.assertEqual(status, 'Звіт готовий')
        expected = (ROOT / 'docs/demo1/expected_small.txt').read_text(encoding='utf-8')
        self.assertEqual(report + '\n', expected)

    def test_new_report_uses_selected_tariff_and_half_open_period(self) -> None:
        self.run_report()
        status, report = self.run_report(tariff='two_zone', start='2026-01-15T00:15:00Z',
                                         end='2026-01-15T00:30:00Z')
        self.assertEqual(status, 'Звіт готовий')
        self.assertIn('Інтервалів: 1\nЕнергія: 0.5 kWh\nВартість: 0.63 UAH', report)

    def test_legacy_config_supplies_only_the_configured_tariff(self) -> None:
        demo_config = ROOT / 'config/tariffs.demo.json'
        self.assertEqual(tuple(cli.load_tariffs(demo_config)), ('single',))
        status, report = self.run_report(config=demo_config)
        self.assertEqual(status, 'Звіт готовий')
        self.assertIn('Вартість: 2.50 UAH', report)

    def test_input_errors_leave_controller_available_for_another_report(self) -> None:
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            config = folder / 'invalid.json'
            config.write_text('[]', encoding='utf-8')
            cases = [({'csv': ''}, 'Виберіть файл'),
                     ({'csv': folder / 'missing.csv'}, 'Input CSV not found'),
                     ({'start': '2026-01-15T00:00:00'}, 'explicit timezone'),
                     ({'config': config}, 'expected an object')]
            for options, message in cases:
                with self.subTest(options=options):
                    status, output = self.run_report(**options)
                    self.assertEqual(status, 'Помилка')
                    self.assertIn(message, output)
        self.assertEqual(self.run_report()[0], 'Звіт готовий')

    def test_import_does_not_require_tkinter_or_open_a_window(self) -> None:
        script = 'import sys; sys.modules["tkinter"] = None; import energyhome.ui'
        result = subprocess.run(
            [sys.executable, '-c', script], capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_gui_command_launches_window(self) -> None:
        with patch('energyhome.ui.launch_app') as launch:
            self.assertEqual(cli.main(['gui']), 0)
        launch.assert_called_once_with()

    def test_running_report_locks_inputs_until_its_result_is_shown(self) -> None:
        try:
            import tkinter as tk
            from tkinter import filedialog, ttk
        except ImportError as error:
            self.skipTest(str(error))
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.addCleanup(root.destroy)
        root.withdraw()
        with patch.object(tk, 'Tk', return_value=root), patch.object(root, 'mainloop'):
            ui.launch_app()
        controls = [widget for widget in root.winfo_children()
                    if isinstance(widget, (ttk.Entry, ttk.Combobox, ttk.Button))]
        csv_entry, config_entry = [widget for widget in controls if type(widget) is ttk.Entry][:2]
        config_picker = [widget for widget in controls if isinstance(widget, ttk.Button)
                         and widget['text'] == 'Огляд…'][1]
        submit = next(widget for widget in controls if isinstance(widget, ttk.Button)
                      and widget['text'] == 'Показати звіт')
        csv_entry.insert(0, str(CSV))
        with patch.object(ui, 'Thread') as worker, patch.object(root, 'after') as after:
            submit.invoke()
            self.assertTrue(all(widget.instate(['disabled']) for widget in controls))
            with patch.object(filedialog, 'askopenfilename') as picker:
                config_picker.invoke()
                picker.assert_not_called()
            job = worker.call_args.kwargs
            job['target'](*job['args'])
            after.call_args.args[1]()
        self.assertTrue(all(widget.instate(['!disabled']) for widget in controls))
        self.assertTrue(config_entry.instate(['readonly']))
