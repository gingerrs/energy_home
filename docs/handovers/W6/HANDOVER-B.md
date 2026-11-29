# Handover Report: Week 6 (Роль B: Scenario I/O & Atomic Round-Trip Export)

* **Виконавець:** Діана (Роль B)
* **Reviewer:** Аня
* **Компонент:** `src/energyhome/dataio.py`, `config/scenarios/*.json`, `tests/test_dataio_w6.py`
* **Гілка:** `diana/w6-B`

---

## 1. Що реалізовано

* **`load_scenario(path: Path | str) -> OptimizationRequest`:**
  * Зчитує JSON-сценарій оптимізації за `schema_version = 1`.
  * Валідує набір кореневих полів, межі періоду (`period`, обов'язкові часові пояси та `end > start`) і крок дискретизації (`step_minutes > 0`).
  * Делегує побудову та валідацію будинку, приладів і тарифного реєстру доменним методам `House.from_dict` і `tariffs_from_dict` без дублювання бізнес-правил.
  * Передає `windows` до запиту як об’єкти `AllowedWindow`. Обидві межі включні
    й задають час старту. Повний цикл має вміститись у період сценарію.
  * Перетворює всі помилки читання, парсингу або схеми на єдиний виняток `DataImporterError`.

* **Атомарний запис (`_atomic_write_json`):**
  * Кожен запис має унікальний тимчасовий файл у тій самій директорії.
    Після закриття файла `os.replace` атомарно оновлює призначення.
    Тимчасові блокування файла у Windows мають обмежену кількість повторних спроб.
  * У разі помилки серіалізації чи I/O тимчасовий файл видаляється, а попередній валідний файл на диску залишається недоторканим.

* **Круговий експорт (`save_schedule`, `save_results`):**
  * `save_schedule` атомарно зберігає розклад (`Schedule`) із зазначенням одиниць вимірювання часу (`minutes`) та часової зони (`timezone`).
  * `Schedule.from_dict` читає експортований розклад разом із полем `units`.
  * `save_results` зберігає початковий і оптимізований розклади, вартість,
    енергію та перенесені запуски. Початковий розклад може бути `null` для
    старих результатів, створених до появи `baseline_schedule`.

* **Спільні фікстури для ролей C, D та E (`config/scenarios/`):**
  * `known_savings.json` — сценарій із відомою економією (4.00 UAH при перенесенні пральної машини з денної зони в нічну).
  * `no_savings.json` — сценарій без економії (однозонний тариф 3.0 UAH/kWh).
  * `impossible.json` — сумарне навантаження перевищує ліміт потужності при
    кожному дозволеному старті.

---

## 2. Модульні тести та перевірка

У `tests/test_dataio_w6.py` є 8 модульних тестів:
1. `test_fixtures_and_schedule_roundtrip` — валідність усіх 3 фікстур і круговий цикл `load -> save_schedule -> load` зі збереженням приладів, ставок і `timezone`.
2. `test_missing_file_and_malformed_json` — обробка відсутнього файлу, битого JSON та кореневого масиву замість об'єкта.
3. `test_unknown_schema_version_and_root_fields` — відхилення невідомої `schema_version`, відсутніх або зайвих полів.
4. `test_invalid_scenario_values` — перевірка невідомого `tariff_id`, некоректного `period` і `step_minutes <= 0`.
5. `test_save_results_and_atomic_write_safety` — перевірка експорту `OptimizationResult` та збереження попереднього файлу при збої атомарного запису.
6. `test_loaded_window_limits_start_and_leaves_room_for_a_complete_cycle` —
   передача вікна з JSON до валідатора, включність останнього старту й відмова
   після межі або при перевищенні ліміту потужності.
7. `test_concurrent_writes_use_distinct_temporary_paths` — два записи
   завершуються успішно, вихідний JSON є цілісним.
8. `test_retry_preserves_staged_json_on_windows_sharing_errors` —
   повторна спроба використовує той самий завершений тимчасовий файл.

### Команди для перевірки (Reviewer: Аня)
```powershell
$env:PYTHONPATH="./src"; python -m unittest tests/test_dataio_w6.py -v
$env:PYTHONPATH="./src"; python -m unittest discover -s tests -v
```
