# Передача W7-A — BatterySpec і конфігурації енергетичних сценаріїв

Авторка: Маргарита. Reviewer: @ass aa. Наступний власник ролі A: _вказати_.
Завдання: W7-A. Покриття: R01, R02, R04, R08, R13.
Гілка `marharyta/w7`, ціль PR — `main`. База — `anna/w6` (W6-A, коміт `08695de`), бо
W6 ще не злито. Перевірено злиття разом з `marharyta/w6` (W6-A + W6-B + W6-E) і
`feature/andrii-w6-D-pivots`: конфліктів немає, 334 тести OK.

## Результат

- `src/energyhome/domain.py`:
  - `BatterySpec`, `SolarSystem`, `EnergyFlows`;
  - `House(..., battery=None, solar=None)` і house JSON версії 2;
  - `_parse_obj(..., versions=...)` — дозволені версії схеми.
- `config/house_battery.json` — валідний приклад будинку v2 з батареєю й сонцем.
- `tests/test_battery_w7.py` — 4 нові unittest.

88 непорожніх рядків у `domain.py` разом з docstrings, близько 70 без них.

## Контракт батареї

`BatterySpec(capacity_kwh, initial_soc_kwh, charge_kw, discharge_kw, eta_charge,
eta_discharge)` — frozen dataclass, усі параметри обов'язкові.

| Поле | Одиниця | Межі |
|---|---|---|
| `capacity_kwh` | kWh | > 0, скінченне |
| `initial_soc_kwh` | kWh | 0 ≤ SOC ≤ `capacity_kwh` |
| `charge_kw`, `discharge_kw` | kW | > 0, скінченні; окремі ліміти заряду й розряду |
| `eta_charge`, `eta_discharge` | частка | (0, 1]; окремі ККД |

**SOC** — енергія, яка зберігається **всередині** батареї.
- Заряд потужністю P kW протягом h годин бере з будинку P·h kWh і додає до SOC
  P·h·`eta_charge`.
- Розряд віддає будинку P·h kWh і забирає з SOC P·h / `eta_discharge`.
- Втрати лягають на SOC, а не на облік будинку.

`bool`, NaN, ∞ і від'ємні значення дають `ValidationError`. Межі SOC 0 і capacity
та ККД = 1 допустимі.

JSON: `{"schema_version": 1, "type": "battery", ...6 полів}`. Зайве, відсутнє поле або
чужий `type` дають `ValidationError`.

## Сонце й енергобаланс

- `SolarSystem(system_id, peak_kw)` — лише конфігурація установки. Генерацію треба
  передавати **окремим** невід'ємним `LoadProfile`, а не віднімати від навантаження:
  `LoadProfile` і далі не допускає від'ємних значень.
- `EnergyFlows(load_kwh, generation_kwh=0, grid_import_kwh=0, grid_export_kwh=0,
  battery_charge_kwh=0, battery_discharge_kwh=0)` — потоки за інтервал чи період, усі
  ≥ 0 kWh. Конструктор перевіряє баланс з допуском 1e-9 kWh:

  `load + battery_charge + grid_export = generation + battery_discharge + grid_import`

  Експорт тому не можна сховати як від'ємне навантаження, і енергія не зникає.

## Версії house JSON

| Версія | Поля | Коли пишеться |
|---|---|---|
| 1 | `house_id`, `meter`, `devices`, `synthetic?` | будинок без батареї й сонця — як раніше |
| 2 | ті самі + `battery?`, `solar?` | лише якщо є батарея чи сонце |

Старий `config/house.json` і сценарії W6-B (v1) читаються й зберігаються побайтово як
раніше. Ключ `battery` у v1 або версія 3 дають `ValidationError`.

## Пропозиція для C (W7-C), на погодження

Поля результату диспетчеризації, щоб не дублювати баланс:

- `BatteryResult`: `soc_kwh: list[float]` (на початок кожного інтервалу + кінець),
  `charge_kw`, `discharge_kw` (по інтервалах, невід'ємні, не одночасно > 0);
- `DispatchResult`: `battery: BatteryResult`, `flows: EnergyFlows` (сума за період),
  `cost_uah`.
- C має перевіряти, що `soc_kwh` не виходить за [0, capacity], а потужності — за
  `charge_kw`/`discharge_kw`. Сумарний баланс перевіряє сам `EnergyFlows`.

## Конфіги для B, C, E

- **Валідний:** `config/house_battery.json` — `config/house.json` + батарея 10 kWh
  (SOC 5, 3/2.5 kW, ККД 0.95/0.9) + сонце `roof_pv` 4.2 kW, `schema_version: 2`.
- **Некоректні** (є в тестах): SOC −0.1 або 10.01, ККД 0, 1.01 чи −0.5, ємність 0 або −1,
  потужність 0 чи −2, `true`, NaN, зайве поле, відсутнє `eta_charge`, `battery` у v1,
  версія 3.

## Відтворення

Python 3.11+, з кореня репозиторію (Windows: `$env:PYTHONPATH="src"`):

```sh
PYTHONPATH=src python -m unittest tests/test_battery_w7.py -v
PYTHONPATH=src python -m unittest discover -s tests
```

```python
from energyhome.domain import BatterySpec, House
import json
house = House.from_dict(json.load(open('config/house_battery.json', encoding='utf-8')))
print(house.battery, house.solar)
```

Пройшли всі 306 тестів на базі `anna/w6`: 4 нові, 1 пропущений тест GUI.

## Обмеження

- `load_scenario` (W6-B) поки передає будинок як є. Батарея з house v2 потрапить у
  `OptimizationRequest.house.battery`, але оптимізатори W6/W7 її ще не використовують.
- `SolarSystem` описує лише установку. Генераційний профіль і його джерело (CSV чи
  модель) — задача B/C.
- Ємність не деградує, саморозряду немає, мінімальний SOC — 0.

## До приймання

Злити W6-A, погодити поля `BatteryResult`/`DispatchResult` з C, додати посилання на PR,
провести review й усну передачу. Наявність PR ще не означає, що ці кроки пройдено.
