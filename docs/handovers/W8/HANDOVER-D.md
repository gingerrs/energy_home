# Передача W8-D — відтворюваний notebook та фінальна аналітика Demo 2
Відповідальна: Діана. Reviewer: Аня.

## Результат і межі

У `notebooks/report.ipynb` побудовано повний відтворюваний пайплайн Demo 2 (`джерело/якість даних -> тарифи -> оптимізація -> батарея -> графіки -> висновки`), де всі розрахунки та зведення виконуються виключно через публічні функції модулів `dataio`, `domain`, `core` та `analytics` (`weekly_summaries`, `compare_schedule_summary`, `battery_scenario_summary`) без дублювання формул у клітинках. Збережено 4 різні типи графіків (`plot_daily_profile`, `plot_device_stack`, `plot_heatmap`, `plot_histogram`) у `figures/`.

## Перевірка та тести

Додано 5 регресійних юніт-тестів у `tests/test_analytics_w8.py`:
1. `test_final_grouping_preserves_decimal_totals` — перевірка підсумкового тижневого групування (`weekly_summaries`) без втрати точності округлення `Decimal`.
2. `test_empty_period_handling_and_error` — edge/error case для порожнього профілю (`daily_summaries`) та порожнього періоду у річному звіті (`build_annual_report` викликає `ValueError`).
3. `test_savings_units_and_zero_energy_saving_on_shift` — перевірка одиниць вимірювання (`UAH`, `kWh`) у `compare_schedule_summary` та `battery_scenario_summary` і підтвердження нульової економії енергії (`0.0 kWh`) при тарифному зсуві розкладу.
4. `test_four_plot_types_render_and_save_headless` — перевірка побудови та збереження у headless-режимі всіх 4 типів графіків і кривої економії.

```powershell
python -m unittest tests/test_analytics_w8.py -v
python -m unittest discover -s tests -v
```