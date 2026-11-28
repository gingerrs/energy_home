# Передача W6-E — оптимізація в GUI та CLI

Авторка: Маргарита. Reviewer: @ass aa. Наступний власник ролі E: _вказати_.
Завдання: W6-E. Покриття: R01, R02, R10, R12.
Гілка `marharyta/w6`, база — `anna/w5` (коміт `96343ef`, GUI з W5-E), ціль PR — `main`
після злиття W5-E.

## Результат

- `src/energyhome/cli.py`:
  - команда `optimize --scenario PATH --method greedy|exact` (типово `greedy`);
  - спільна операція `optimize_scenario(path, method, limit_kw=None)`;
  - функція `optimization_status(error)`, яка називає стан помилки.
- `src/energyhome/ui.py`:
  - у вікні звіту з'явилися поля «Сценарій (JSON)» і «Ліміт будинку, kW», вибір
    `greedy`/`exact` і кнопка **Оптимізувати**;
  - контролер `_run_optimization` без Tk.
- `tests/test_optimize_w6.py` — 4 нові unittest.

Нового коду в `cli.py` і `ui.py` — 84 непорожні рядки разом з імпортами й docstrings.
Правил оптимізації тут немає. GUI і CLI викликають ту саму `optimize_scenario`, а вона
викликає оптимізатор C.

## Як це працює

1. `optimize_scenario` завантажує сценарій функцією `dataio.load_scenario(path)` з W6-B
   і отримує `OptimizationRequest`.
2. Якщо у формі задано ліміт, будинок перебудовується з новим `EnergyMeter`. Прилади й
   решта запиту не змінюються.
3. Метод вибирає функцію з `core`: `greedy` → `optimize_greedy`, `exact` →
   `optimize_exact_small` (W6-C). Повертається `OptimizationResult`.
4. Текст результату:
   - **початковий розклад** — запуски `CyclicDevice` з їхнім `start_minute` від початку
     періоду;
   - **новий розклад** — `result.schedule`;
   - усі поля `SavingsResult` по рядку, тож нові поля з W6-A/C покажуться самі.

Кнопка працює у фоновому потоці, як звіт W5-E. Поки триває оптимізація, усі поля й кнопки
заблоковані, а вікно відповідає й показує стан «Оптимізація…».

## Стани й коди виходу

| Ситуація | Стан у GUI | CLI |
|---|---|---|
| успіх | «Оптимізацію завершено» + обидва розклади й економія | stdout, код 0 |
| `ScheduleConflictError` / `ValidationError` | «Неможливий розклад» + повідомлення A/C, без таблиці | stderr, код 1 |
| помилка класу `SearchLimitError` | «Перевищено межу перебору exact» | stderr, код 1 |
| інша `EnergyError`, нечисловий ліміт, немає файлу | «Помилка» + текст | stderr, код 1 |
| невідомий `--method` або немає `--scenario` | — | argparse, код 2 |

Таблиця з'являється лише після успіху, тож неможливий сценарій ніколи не показується як
«успішний» порожній розклад.

## Що чекаю від інших ролей (пропозиція API на погодження всіма п'ятьма)

Цих функцій ще немає ні в `main`, ні в гілках, тому W6-E підключається до них за назвами
з карток:

- **W6-B:** `dataio.load_scenario(path) -> OptimizationRequest`.
- **W6-C:** `core.optimize_greedy(request)` і `core.optimize_exact_small(request)`, обидві
  `-> OptimizationResult`. Для перевищення межі перебору — клас помилки з назвою
  `SearchLimitError` (нащадок `EnergyError`).
- **W6-A:** вікна запуску (`AllowedWindow`) — усередині `OptimizationRequest`, який будує
  B. Порушення дають `ScheduleConflictError` або `ValidationError` з `device_id`.

Поки їх немає, `optimize` чесно відповідає `Not integrated yet: dataio.load_scenario or
core.optimize_greedy` з кодом 1. Якщо назви чи параметри в C/B вийдуть інші, треба змінити
лише словник `OPTIMIZERS` і два рядки з `getattr` у `optimize_scenario`.

## Відтворення

Python 3.11+, з кореня репозиторію (Windows: `$env:PYTHONPATH="src"`):

```sh
PYTHONPATH=src python -m unittest tests/test_optimize_w6.py -v
PYTHONPATH=src python -m unittest discover -s tests
python -m energyhome optimize --scenario data/demo/scenario_small.json --method exact
python -m energyhome gui
```

На базі `anna/w5` пройшли 261 тест: 4 нові, 1 пропущений тест GUI без дисплея.
Останні дві команди запрацюють після інтеграції W6-B і W6-C. Шлях до файлу сценарію —
приклад, точну назву дасть W6-B.

Тести підставляють оптимізатор і завантажувач через параметри `optimizers=` і `load=`, а
`House`, `Schedule`, `SavingsResult` і тарифи — справжні:

- контролер передає ліміт 3.5 kW, зберігає прилади й показує початковий запуск
  `washer` о 01:00 та новий о 22:00, а також `savings_uah`;
- `greedy` і `exact` викликають різні функції;
- неможливий розклад, межа перебору, нечисловий ліміт і відсутній файл дають свої стани
  без таблиці;
- CLI: успіх 0, помилка сценарію 1, невідомий метод 2.

## Обмеження й наступні кроки

- **Приймання з реальним малим fixture можливе лише після W6-B і W6-C**: тоді треба
  додати тест на справжньому файлі сценарію без підстановок.
- Вікна запуску поки показуються лише через сценарій. Редагування вікон у формі можна
  додати, коли W6-A зафіксує поля `AllowedWindow`.
- Числова економія зараз береться з `SavingsResult`. Коли W6-D додасть
  `compare_schedule_summary`, таблицю before/after варто показувати з неї.
- Вигляд вікна не перевірено. У моєму середовищі немає Tkinter, тому тестується
  контролер. Перевірте вручну на Windows: `python -m energyhome gui`.

## До приймання

Злити W5-E (`anna/w5`), інтегрувати W6-B і W6-C, додати тест на реальному fixture, додати
рядок W6 в `docs/handovers/README.md`, посилання на PR, review і усну передачу.
Наявність PR ще не означає, що ці кроки пройдено.
