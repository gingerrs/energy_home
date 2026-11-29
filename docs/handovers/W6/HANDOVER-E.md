# Передача W6-E — оптимізація в GUI та CLI

Авторка: Маргарита. Reviewer: Андрій. Наступний власник ролі E: Андрій.
Завдання: W6-E. Покриття: R01, R02, R10, R12.
Гілка `marharyta/w6`, ціль PR — `main`. База — `anna/w6-b-windows` (коміт `f433ed1`):
це `main` з W5 (`8ff9dca`) плюс W6-A (`Schedule.validate`, `AllowedWindow`) і W6-B
(`load_scenario`, `config/scenarios/`), поки їх не злито.

## Результат

- `src/energyhome/cli.py`:
  - команда `optimize --scenario PATH --method greedy|exact` (типово `greedy`);
  - спільна операція `optimize_scenario(path, method, limit_kw=None)`;
  - функція `optimization_status(error)`, яка називає стан помилки.
- `src/energyhome/ui.py`:
  - у вікні звіту з'явилися поля «Сценарій (JSON)» і «Ліміт будинку, kW», вибір
    `greedy`/`exact` і кнопка **Оптимізувати**;
  - контролер `_run_optimization` без Tk.
- `tests/test_optimize_w6.py` — 4 нові unittest на справжніх сценаріях W6-B.

77 рядків власного коду. Разом з імпортами й docstrings — 89 непорожніх рядків. Правил
розкладу тут немає. GUI і CLI викликають ту саму `optimize_scenario`. Сценарій читає
`dataio.load_scenario` (B), обмеження перевіряє `Schedule.validate` (A), розклад шукає
оптимізатор C.

## Як це працює

1. `load_scenario(path)` (W6-B) повертає `OptimizationRequest` з будинком, тарифом,
   періодом, кроком і `windows: {device_id: AllowedWindow}`.
2. Якщо у формі задано ліміт, будинок перебудовується з новим `EnergyMeter`. Прилади,
   вікна й решта запиту не змінюються.
3. Метод вибирає функцію з `core`: `greedy` → `optimize_greedy`, `exact` →
   `optimize_exact_small`. Повертається `OptimizationResult`.
4. Текст результату:
   - метод і ліміт;
   - вікна старту (хвилини від початку періоду);
   - **початковий розклад** — `CyclicDevice` з їхнім `start_minute`;
   - **новий розклад** — `result.schedule`;
   - вартість до → після й економія в UAH і %, з `SavingsResult`.

Кнопка працює у фоновому потоці, як звіт W5-E. Поки триває оптимізація, усі поля й кнопки
заблоковані, а вікно відповідає й показує стан «Оптимізація…».

## Стани й коди виходу

| Ситуація | Стан у GUI | CLI |
|---|---|---|
| успіх | «Оптимізацію завершено» + обидва розклади й економія | stdout, код 0 |
| `ScheduleConflictError` / `ValidationError` (A/C) | «Неможливий розклад» + повідомлення, без таблиці | stderr, код 1 |
| помилка класу `SearchLimitError` (C) | «Перевищено межу перебору exact» | stderr, код 1 |
| `DataImporterError` (B), нечисловий ліміт, немає файлу | «Помилка» + текст | stderr, код 1 |
| оптимізатор C ще не злитий | «Помилка: Ще не інтегровано: core.optimize_…» | stderr, код 1 |
| невідомий `--method` або немає `--scenario` | — | argparse, код 2 |

Таблиця з'являється лише після успіху, тож неможливий сценарій ніколи не показується як
«успішний» порожній розклад.

## Стан інтеграції

| Роль | Що використовує W6-E | Стан |
|---|---|---|
| W6-A | `AllowedWindow`, `Schedule.validate`, `ScheduleConflictError ⊂ ValidationError` | у базі гілки; тести використовують справжній validate |
| W6-B | `dataio.load_scenario`, `config/scenarios/*.json` | у базі гілки; тести читають справжні файли |
| W6-C | `core.optimize_greedy`, `core.optimize_exact_small`, `SearchLimitError` | **ще немає в жодній гілці** |
| W6-D | `compare_schedule_summary(before, after, savings)` | у гілці `feature/andrii-w6-D-pivots`; поки не підключено |

Коли W6-C з'явиться під цими назвами, `optimize` запрацює без змін у коді. Якщо назви
будуть інші, треба змінити лише словник `OPTIMIZERS` у `cli.py`. Таблицю before/after
з `compare_schedule_summary` варто показати, коли C дасть профілі до й після.

## Відтворення

Python 3.11+, з кореня репозиторію (Windows: `$env:PYTHONPATH="src"`):

```sh
PYTHONPATH=src python -m unittest tests/test_optimize_w6.py -v
PYTHONPATH=src python -m unittest discover -s tests
python -m energyhome optimize --scenario config/scenarios/known_savings.json --method exact
python -m energyhome gui
```

Пройшли всі 312 тестів: 4 нові, 1 пропущений тест GUI без дисплея. До злиття W6-C третя
команда відповідає «Ще не інтегровано: core.optimize_exact_small» з кодом 1.

Тести читають справжні `known_savings.json` і `impossible.json` через `load_scenario`.
Замість W6-C стоїть заміна, яка ставить пральну машину на інший час і перевіряє розклад
справжнім `Schedule.validate`:

- **реальний fixture:** ліміт 4.5 kW доходить до оптимізатора, вікно `washer 0–900`
  з файлу не губиться. Показано початковий запуск о 12:00, новий о 23:00 і «Економія:
  4.00 UAH (50.0%)»;
- `greedy` і `exact` викликають різні функції;
- **неможливі розклади:** `impossible.json` (1.0 + 4.5 kW > 4.0 kW) і ліміт 2.1 kW для
  `known_savings` дають «Неможливий розклад» з повідомленням A і без таблиці. Окремо
  перевірено межу перебору, нечисловий ліміт, відсутній файл і порожній шлях;
- **CLI:** успіх 0, відсутній сценарій 1, невідомий метод 2.

## Обмеження

- Повне приймання з реальним оптимізатором можливе лише після W6-C. Тоді в тестах
  треба прибрати `optimizers=` і перевірити справжній результат на `known_savings.json`.
- Вікна у формі лише показуються в результаті, а редагуються в JSON-сценарії.
- Вигляд вікна не перевірено, бо в моєму середовищі немає Tkinter. Перевірте вручну на
  Windows: `python -m energyhome gui`.
- Рядок W6 в `docs/handovers/README.md` не додано, щоб не конфліктувати з PR W6-D, який
  уже змінює цей файл.

## До приймання

Злити W6-A і W6-B, дочекатися W6-C і перевірити `optimize` на `known_savings.json` без
заміни. Додати посилання на PR, провести review й усну передачу. Наявність PR ще не
означає, що ці кроки пройдено.
