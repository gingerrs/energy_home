from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from matplotlib.figure import Figure

from energyhome.analytics import (
    battery_scenario_summary,
    pivot_day_hour,
    plot_heatmap,
    plot_histogram,
    plot_savings_curve,
    profile_to_dataframe,
)
from energyhome.core import (
    BatteryResult,
    DispatchPolicy,
    DispatchResult,
    simulate_battery,
)
from energyhome.domain import BatterySpec, EnergyFlows, LoadProfile, Tariff


class _FlatTariff(Tariff):
    """Простий фіксований тариф для юніт-тестів."""

    def __init__(self, tariff_id: str, rate: float, timezone_name: str = "UTC") -> None:
        self.tariff_id = tariff_id
        self.rate = rate
        self.timezone_name = timezone_name

    def rate_at(self, ts: datetime) -> float:
        return self.rate

    def zone_at(self, ts: datetime) -> str:
        return "flat"


def _make_tariff() -> Tariff:
    """Створити простий фіксований тариф для тестів."""
    return _FlatTariff(tariff_id="flat_test", rate=4.32, timezone_name="UTC")


def _make_profile(hours: int = 4, power_kw: float = 1.5) -> LoadProfile:
    """Створити 15-хвилинний профіль навантаження на задану кількість годин."""
    start = datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc)
    step = 15
    count = hours * (60 // step)
    timestamps = [start + timedelta(minutes=step * i) for i in range(count)]
    powers = [power_kw for _ in range(count)]
    return LoadProfile(timestamps=timestamps, power_kw=powers, resolution_minutes=step)


class TestAnalyticsW7(unittest.TestCase):
    """Юніт-тести для аналітики та графіків ролі D (W7-D)."""

    def test_heatmap_and_histogram_shape_and_units(self) -> None:
        """Перевіряє форму, підсумки та одиниці heatmap і histogram."""
        profile = _make_profile(hours=4, power_kw=2.0)
        frame = profile_to_dataframe(profile, timezone_name="UTC")
        pivot = pivot_day_hour(frame, timezone_name="UTC")

        self.assertEqual(pivot.shape[1], 24)
        self.assertGreaterEqual(pivot.shape[0], 1)
        self.assertEqual(pivot.attrs.get("unit"), "kW")

        with tempfile.TemporaryDirectory() as tmp_dir:
            heatmap_path = Path(tmp_dir) / "heatmap.png"
            fig_hm = plot_heatmap(pivot, output_path=heatmap_path)
            self.assertIsInstance(fig_hm, Figure)
            self.assertTrue(heatmap_path.exists())
            self.assertGreater(heatmap_path.stat().st_size, 0)

        values = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
        with tempfile.TemporaryDirectory() as tmp_dir:
            hist_path = Path(tmp_dir) / "histogram.png"
            fig_hist = plot_histogram(values, bins=3, unit="kW", output_path=hist_path)
            self.assertIsInstance(fig_hist, Figure)
            self.assertEqual(fig_hist.axes[0].get_xlabel(), "Значення (kW)")
            self.assertTrue(hist_path.exists())
            self.assertGreater(hist_path.stat().st_size, 0)

    def test_savings_curve_endpoint_and_battery_scenario_summary(self) -> None:
        """Перевіряє кінцеву точку кривої економії та таблицю сценаріїв батареї."""
        load = _make_profile(hours=2, power_kw=1.2)
        tariff = _make_tariff()
        battery_spec = BatterySpec(
            capacity_kwh=5.0,
            initial_soc_kwh=2.5,
            charge_kw=2.0,
            discharge_kw=2.0,
            eta_charge=0.95,
            eta_discharge=0.95,
        )
        policy = DispatchPolicy(charge_below_rate=3.0, discharge_above_rate=4.0)

        dispatch: DispatchResult = simulate_battery(load, tariff, battery_spec, policy)
        self.assertIsInstance(dispatch.battery, BatteryResult)
        self.assertIsInstance(dispatch.flows, EnergyFlows)

        with tempfile.TemporaryDirectory() as tmp_dir:
            curve_path = Path(tmp_dir) / "savings_curve.png"
            fig_curve = plot_savings_curve(
                dispatch.cumulative_savings_uah,
                timestamps=load.timestamps,
                output_path=curve_path,
            )
            self.assertIsInstance(fig_curve, Figure)
            line = fig_curve.axes[0].lines[0]
            self.assertAlmostEqual(
                float(line.get_ydata()[-1]),
                dispatch.net_savings_uah,
                places=6,
            )
            self.assertTrue(curve_path.exists())

        summary_df = battery_scenario_summary(dispatch)
        self.assertIn("no_battery", summary_df.index)
        self.assertIn("battery", summary_df.index)
        self.assertIn("delta", summary_df.index)
        self.assertIn("cost_uah", summary_df.columns)
        self.assertGreater(dispatch.restoration_cost_uah, 0.0)
        self.assertEqual(summary_df.loc["battery", "restoration_cost_uah"],
                         dispatch.restoration_cost_uah)
        self.assertAlmostEqual(summary_df.loc["delta", "cost_uah"],
                               dispatch.baseline_cost_uah - dispatch.cost_uah
                               - dispatch.restoration_cost_uah, delta=0.01)

    def test_battery_summary_uses_solar_in_baseline(self) -> None:
        load = _make_profile(hours=1, power_kw=2.0)
        generation = LoadProfile(load.timestamps, [0.0, 3.0, 0.0, 3.0], 15)
        battery = BatterySpec(
            capacity_kwh=5.0, initial_soc_kwh=1.0, charge_kw=2.0, discharge_kw=2.0,
            eta_charge=0.95, eta_discharge=0.95,
        )
        dispatch = simulate_battery(load, _make_tariff(), battery, DispatchPolicy(3.0, 4.0),
                                    generation=generation)
        summary = battery_scenario_summary(dispatch)
        self.assertEqual(summary.loc["no_battery", "grid_import_kwh"], 1.0)
        self.assertEqual(summary.loc["no_battery", "grid_export_kwh"], 0.5)
        self.assertEqual(summary.loc["battery", "grid_export_kwh"], 0.5)
        self.assertGreater(summary.loc["delta", "grid_import_kwh"], 0.0)

    def test_savings_curve_rejects_mismatched_timestamps(self) -> None:
        with self.assertRaises(ValueError):
            plot_savings_curve([1.0], timestamps=[])

    def test_empty_and_constant_edge_cases(self) -> None:
        """Перевіряє edge-кейси з порожніми та константними даними у headless-режимі."""
        empty_pivot = pd.DataFrame(columns=list(range(24)), dtype="float64")
        empty_pivot.attrs["unit"] = "kW"
        fig_empty_hm = plot_heatmap(empty_pivot)
        self.assertIsInstance(fig_empty_hm, Figure)

        const_values = [1.5, 1.5, 1.5, 1.5]
        fig_const_hist = plot_histogram(const_values, bins=[0, 1, 2, 3], unit="kW")
        heights = [bar.get_height() for bar in fig_const_hist.axes[0].patches]
        self.assertEqual(heights, [0, 4, 0])

        fig_empty_curve = plot_savings_curve([])
        self.assertIsInstance(fig_empty_curve, Figure)


if __name__ == "__main__":
    unittest.main()
