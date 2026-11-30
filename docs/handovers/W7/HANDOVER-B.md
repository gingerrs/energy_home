# Передача W7-B

Виконавиця Anna Yarosh. Reviewer Маргарита. [Задача в Notion](https://app.notion.com/p/3f57884616a381b28d3ec6edc850a9e2)

`generate_consumption_scenario` повертає `ConsumptionScenario` з сумарним `total`,
профілями `components` і JSON-сумісним `manifest`. Протягом кожних 24 годин від `start`
генератор використовує `FixedDevice`, `CyclicDevice` і `ThermostaticDevice` з W2-A.
Профілі включають фон `base`, роутер `router`, пральну машину `washer` і бойлер `boiler`.
Моделі приладів створюють повні профілі через `profile_for`. Шум додається один раз
до суми потужностей і обмежений `±noise_kw`. Мінімум сумарного навантаження — 0 kW.
`noise_kw=0` дає контрольний профіль 22.2 kWh за добу для `normal`.

## Спільні файли для C, D та E

У `data/demo/w7/` кожному CSV відповідає маніфест `*.quality.json` з тією ж основою назви.
CLI та GUI читають із нього фактичний крок навантаження.
`period` — `[start, end)`, мітки інтервалів і межі записані в UTC.
Крок у хвилинах задає `step_minutes`, потужність має одиницю `kW`.
Для енергії інтервалу помножте потужність на `step_minutes / 60`.

| Набір | Крок | Інтервали | Призначення |
|---|---:|---:|---|
| `normal` | 15 хв | 96 | Добове навантаження з вечірнім піком |
| `peak` | 15 хв | 96 | Потужності компонентів ×2 для перевірки великих навантажень |
| `low-load` | 15 хв | 96 | Потужності компонентів ×0.2 для перевірки малих навантажень |
| `empty` | 15 хв | 0 | Порожній період, CSV містить заголовок |
| `historical-hourly` | 60 хв | 192 | 8 синтетичних діб. Останню можна відкласти для перевірки прогнозу |
| `solar-hourly` | 60 хв | 24 | Синтетична денна крива, сітка першої доби `historical-hourly` |

## Запуск і читання

Після `python -m pip install -e .` у корені репозиторію:

```python
from pathlib import Path

from energyhome.dataio import (
    SourceConfig, export_csv, generate_consumption_scenario, load_demo_profile,
    load_domain_json, save_domain_json,
)

folder = Path('data/generated/w7')
scenario = generate_consumption_scenario('normal', seed=42)
csv_path = export_csv(folder / 'normal.csv', scenario)
manifest_path = save_domain_json(csv_path.with_suffix('.quality.json'), scenario.manifest)
manifest = load_domain_json(manifest_path)
config = SourceConfig(step_minutes=manifest['step_minutes'])
load = load_demo_profile(csv_path, config)
```

`power_kw` — сумарне навантаження. Для окремого приладу той самий парсер читає,
наприклад, `SourceConfig(step_minutes=15, power_column='washer_kw')`. Читання
порожнього CSV повертає `None` через `load_demo_profile` або нуль записів через
`iter_meter_csv`. Для `solar-hourly` задайте `step_minutes=60` та
`power_column='generation_kw'`. Це окремий ряд генерації, який використовує ту саму
часову сітку, що й відповідний ряд навантаження.

Для відтворення використовуйте `label`, `seed`, `step_minutes`, `period[0]` як `start`
через `datetime.fromisoformat` та `generation_params.days` і `generation_params.noise_kw`.
Маніфест також містить параметри моделей приладів. Крок генератора має ділити 60 хвилин,
щоб межі роботи приладів збігалися з сіткою. Час `start` має містити часовий пояс.

```sh
python -m unittest discover -s tests -p test_dataio_w7.py -v
python -m unittest discover -s tests -v
```

Параметри `BatterySpec` і модель диспетчеризації додаються у W7-A та W7-C.
Фінальне приймання потребує незалежного рев’ю Маргаритою і усної передачі.
