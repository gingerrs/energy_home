# Передача W6-D — зведені таблиці й порівняння розкладів

Виконавець: Андрій. Reviewer і наступна власниця ролі D: Софія.
База: `main`, `8ff9dca`. Гілка: `feature/andrii-w6-D-pivots`.
Задача: [W6-D](https://app.notion.com/p/3f57884616a381eab4dacd99ce43e09e).
W5-D інтегрована. Контракт SavingsResult є; оптимізатори W6-C ще не інтегровані.

## Дані та API

Нові функції `src/energyhome/analytics.py` працюють із DataFrame W5:
aware DatetimeIndex, числові `power_kw`/`energy_kwh` та `attrs['step_minutes']`.
Значення повинні бути скінченними, невід'ємними й узгодженими з кроком;
перекриття, дублікати, NaT, зворотний порядок, bool/complex та NaN відхиляються.
Інші календарні колонки можуть бути присутні, але дата/година заново
обчислюються за індексом і переданим `timezone_name`, типово Europe/Kyiv.
Вхідні frames, профілі й DTO не змінюються; pandas/NumPy імпортуються ліниво.

- `group_day_hour(frame, timezone_name='Europe/Kyiv') -> DataFrame`:
  MultiIndex `date, hour`, колонки `energy_kwh`, `observed_hours`, `mean_power_kw`.
  Використовує перевірений W5 `dataframe_summary` для розбиття інтервалів і
  `groupby` для місцевих дня/години. Середнє — енергія / покриті години,
  а не середнє незважених середніх. Інтервал на межі години/доби ділиться.
- `pivot_day_hour(frame, timezone_name='Europe/Kyiv') -> DataFrame`:
  рядки — місцеві дати, колонки завжди 0–23, значення — середні kW.
  **Сума клітинок kW не є енергією.** Для фізичного total треба зважувати
  їх на відповідні `group_day_hour.observed_hours`; grouped kWh зберігаються.
- `pivot_device_day(frames: Mapping[str, DataFrame],
  timezone_name='Europe/Kyiv') -> DataFrame`: рядки — device_id, колонки —
  місцеві дати, значення — спостережені kWh. На вхід передаються явно
  розмічені або synthetic профілі кожного приладу. Розділення загального
  показу лічильника на прилади не вигадується. Період — усі календарні дні
  між першою й останньою датою переданих frames, порядок приладів — як у mapping.

Обидві pivot заповнюють відсутні комбінації нулем, мають підписані осі та
`attrs` з одиницею, поясом і missing policy. Це нуль **спостереженого внеску**
або placeholder для показу, а не доказ нульового фактичного споживання.
Для відмінності справжнього нуля від пропуску UI використовує observed_hours.
Невалідні/невідомі числові значення не підміняються нулями.
Порожній load pivot має форму 0×24, порожній device mapping — 0×0;
прилад із порожнім frame лишається рядком навіть без колонок дат.

## DST і контроль фізичних сум

Повторна місцева година об'єднується за енергією та реальною тривалістю:
1 kW у двох осінніх 03:00 — 2 kWh, 2 observed hours, середнє 1 kW.
Навесні відсутня година показується нулем із нульовим покриттям, не вигадується.
Квант розбиття ділить годину та UTC offsets початків/кінців інтервалів:
для Kyiv/UTC це година, для півгодинного DST — пів години або дрібніше.
Інтервали розбиваються в UTC. Локальні дату й годину обчислюємо для кожної
комірки через `ZoneInfo`. Це охоплює і переходи опівночі, як у Гавані,
де година 00:00 може повторитися або бути пропущеною.
Інтервали тривалістю від доби розбиваються похвилинно, щоб не пропустити
перехід між їхніми кінцями; такий великий крок потребує більше пам'яті.

Тести окремим стандартним Python/Fraction-проходом розбивають кожен
37-хвилинний або 25-годинний інтервал на хвилини. Він не викликає production resampler:
енергія, тривалість і середнє по клітинках збігаються для Kyiv (обидва DST),
Kathmandu та Lord Howe (обидва півгодинні DST). Часткові години й північ
додатково перевірені ручними значеннями 1/3 та 13/6 kWh.

## Порівняння розкладів

`compare_schedule_summary(before: LoadProfile, after: LoadProfile,
savings: SavingsResult) -> DataFrame` повертає рядки `before`, `after`, `savings`
та колонки `cost_uah`, `energy_kwh`, `peak_kw`. Тип — float64; metadata містить
одиниці й напрямок різниці: `before - after`. Від'ємні різниці не приховуються.

Обидва профілі повинні мати ту саму UTC-сітку й крок. Вартість надходить із
чинного SavingsResult C; перевіряються скінченні невід'ємні baseline/optimized
та узгодженість savings_uah з їхньою різницею (абсолютний допуск 1e-8 UAH).
SavingsResult не містить енергії/піків: вони обчислюються з переданих профілів.
Енергія рахується через Fraction з фінальним округленням до 4 знаків,
як у core; зміна енергії округлюється після віднімання точних сум.
Поле savings_percent у цю таблицю не входить, ділення на нуль немає.
Порожні профілі й нульова енергія дають скінченні нулі.

Функція не виконує оптимізацію та не перевіряє здійсненність розкладу:
W6-C має передати справжні профілі й SavingsResult для того самого сценарію.
Тарифні розрахунки не дублюються в pandas; C лишається джерелом грошових сум.

[Контрольний fixture](../../../tests/fixtures/w6_shifted_cycle.json) — той самий
цикл 2 kW × 60 хв, перенесений з 22:00 на 00:00 Kyiv. Профілі звірені зі
справжнім CyclicDevice; ціни — з calculate_cost і synthetic two_zone тарифом.

| Сценарій | UAH | kWh | Пік, kW |
|---|---:|---:|---:|
| before | 5.00 | 2.0000 | 2.0 |
| after | 2.50 | 2.0000 | 2.0 |
| savings | 2.50 | 0.0000 | 0.0 |

Це економія грошей 50%, а не економія енергії. Прилад переходить з 15 на
16 січня: device pivot до має [2, 0], після — [0, 2], total незмінний.
[Контрольний JSON для UI](../../analytics/w6_control.json) містить обидві фази,
groupby, дві pivot, підписи/одиниці й comparison без NaN/Infinity.

## Перевірка й використання

```sh
python -m pip install .
python -m pip check
python -m unittest discover -s tests -p test_analytics_w6.py -v
python -m unittest discover -s tests -v
python scripts/check_install.py
```

```python
from energyhome.analytics import (
    compare_schedule_summary, group_day_hour, pivot_day_hour, pivot_device_day,
    profile_to_dataframe,
)

# before/after — профілі одного періоду; savings — результат ролі C.
frame = profile_to_dataframe(after)
coverage = group_day_hour(frame)
load_table = pivot_day_hour(frame)
device_table = pivot_device_day({"washer": profile_to_dataframe(washer_profile)})
comparison = compare_schedule_summary(before, after, savings)
```

Перевірено 2026-11-28: Python 3.12.3, pandas 3.1.1, NumPy 2.5.5.
18 нових unittest; усі 310 (292 попередніх + 18) проходять після звичайного
wheel-встановлення, окремі 15 CLI-тестів, installed smoke та pip check — зелені.
Ruff змінених Python-файлів проходить, рядки не довші за 100 символів.
Попередній W5-конвертер видає deprecation warning dayofweek у pandas 3.1;
це не помилка тестів, попередню реалізацію W5-D тут не змінено.

Нові функції мають 80 непорожніх рядків без imports/docstrings/тестів.
Це явний підрахунок для норми 40–80, не автоматичне підтвердження M01.
У production змінено лише analytics.py; core/domain/dataio/CLI/GUI не змінено.
Залежності не додавалися. Передаються завершені функції та тести, без заглушок.
Незалежне review Софії, командне погодження нового API, усна передача та
інтеграційний прогін зі справжнім результатом W6-C ще потрібні для приймання.
Статус Done до завершення цих кроків не заявляється.
