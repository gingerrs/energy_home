# Передача W6-E — оптимізація в GUI та CLI

Авторка: Маргарита. Reviewer: Андрій. Наступний власник ролі E: Андрій.
Завдання: W6-E. Покриття: R01, R02, R10, R12.
Гілка `marharyta/w6`, ціль PR — `main`.

GUI і CLI використовують одну операцію `optimize_scenario`. Сценарій читає
`dataio.load_scenario`, допустимість перевіряє `Schedule.validate`, а вибраний
метод виконує `core.optimize_greedy` або `core.optimize_exact_small`.

Прилади, тарифи й вікна старту задаються в JSON. У GUI можна змінити ліміт
і вибрати алгоритм. Зміна ліміту зберігає ознаку `House.synthetic`.
На час оптимізації кнопки блокуються, розрахунок виконується у фоновому потоці.
Результат показує обидва розклади, вартість, економію, енергію й пікове
навантаження. Енергія й пік беруться зі зведення W6-D.

| Ситуація | Стан у GUI | CLI |
|---|---|---|
| Успіх | «Оптимізацію завершено» | stdout, код 0 |
| Неможливий розклад | Повідомлення про помилку здійсненності | stderr, код 1 |
| Перевищено межу exact | Окремий стан перебору | stderr, код 1 |
| Відсутній або пошкоджений сценарій | Помилка читання | stderr, код 1 |
| Невідомий метод або відсутній аргумент | — | argparse, код 2 |

## Перевірка

```sh
python -m energyhome optimize --scenario config/scenarios/known_savings.json --method greedy
python -m energyhome optimize --scenario config/scenarios/known_savings.json --method exact
python -m energyhome gui
python -m unittest discover -s tests -p test_optimize_w6.py -v
```

На `known_savings.json` обидва методи дають 4,00 грн економії.
`impossible.json` повертає помилку без таблиці успішного результату.
