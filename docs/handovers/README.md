# Передачі роботи EnergyHome

Документи згруповані за тижнями та ролями. Передачі описують результати ролей; актуальний спільний API наведено в ../spec.md.

## W1

| Роль | Автор | Документ |
|---|---|---|
| A — базові доменні моделі | Anna Yarosh | [HANDOVER-A.md](W1/HANDOVER-A.md) |
| B — імпорт даних | Діана | [HANDOVER-B.md](W1/HANDOVER-B.md) |
| C — розрахунковий рушій | Софія | [HANDOVER-C.md](W1/HANDOVER-C.md) |
| D — аналітика та звіт | Андрій | [HANDOVER-D.md](W1/HANDOVER-D.md) |
| E — CLI та інфраструктура | Маргарита | [HANDOVER-E.md](W1/HANDOVER-E.md) |

## W2

| Роль | Автор | Документ |
|---|---|---|
| A — будинок, лічильник і моделі приладів | Маргарита | [HANDOVER-A.md](W2/HANDOVER-A.md) |
| B — валідація даних і синтетичний профіль | Anna Yarosh | [HANDOVER-B.md](W2/HANDOVER-B.md) |
| C — детектор подій | Діана | [HANDOVER-C.md](W2/HANDOVER-C.md) |
| D — добові й тижневі звіти | Софія | [HANDOVER-D.md](W2/HANDOVER-D.md) |
| E — logging, декоратори та CI | Андрій | [HANDOVER-E.md](W2/HANDOVER-E.md) |
| Виправлення інтеграції W2 | Anna Yarosh | [INTEGRATION-FIXES.md](W2/INTEGRATION-FIXES.md) |

## W3

| Роль | Автор | Документ |
|---|---|---|
| A — дво- й тризонні тарифи | Андрій | [HANDOVER-A.md](W3/HANDOVER-A.md) |
| C — метрики та порівняння тарифів | Anna Yarosh | [HANDOVER-C.md](W3/HANDOVER-C.md) |
| B — chunk pipeline річного набору | Маргарита | [HANDOVER-B.md](W3/HANDOVER-B.md) |

| D — потокові підсумки й графіки | Діана | [HANDOVER-D.md](W3/HANDOVER-D.md) |
| E — період, конфігурація й кеш | Софія | [HANDOVER-E.md](W3/HANDOVER-E.md) |

## W4

| Роль | Автор | Документ |
|---|---|---|
| C — числовий контроль тарифів і метрик Demo 1 | Маргарита | [HANDOVER-C.md](W4/HANDOVER-C.md) |
| B — річний прогін і контроль якості даних | Андрій | [HANDOVER-B.md](W4/HANDOVER-B.md) |
| D — повний звіт Demo 1 на річному потоці | Anna Yarosh | [HANDOVER-D.md](W4/HANDOVER-D.md) |

| A — Schedule і контракти оптимізації | Софія | [HANDOVER-A.md](W4/HANDOVER-A.md) |
| E — наскрізний запуск Demo 1 | Діана | [HANDOVER-E.md](W4/HANDOVER-E.md) |

## W5

| Роль | Автор | Документ |
|---|---|---|
| C — NumPy, накопичувальні суми й benchmark | Андрій | [HANDOVER-C.md](W5/HANDOVER-C.md) |
| D — DataFrame-контракт, resample, rolling і календарні ознаки | Маргарита | [HANDOVER-D.md](W5/HANDOVER-D.md) |

## W6

| Роль | Автор | Документ |
|---|---|---|
| A — обмеження розкладу | Аня | [HANDOVER-A.md](W6/HANDOVER-A.md) |
| B — сценарії та експорт результатів | Діана | [HANDOVER-B.md](W6/HANDOVER-B.md) |
| C — оптимізація | Аня | [HANDOVER-C.md](W6/HANDOVER-C.md) |
| D — зведені таблиці й порівняння розкладів | Андрій | [HANDOVER-D.md](W6/HANDOVER-D.md) |
| E — оптимізація в GUI та CLI | Маргарита | [HANDOVER-E.md](W6/HANDOVER-E.md) |

## Наступні передачі

Додавайте файли за схемою `docs/handovers/W<N>/HANDOVER-<роль>.md`. Вказуйте автора, наступного власника ролі, результат, команди перевірки та обмеження. Зберігайте передачі попередніх тижнів окремо.

W1-A додано за реалізацією Anna Yarosh у `anna/w1` і перевірками спільного fixture. W2-B додано за реалізацією її задачі з валідації та синтетичних даних. W1-E зібрано з оригінального `handover.md` Маргарити (коміт `d8d5d71065703b039f4625539f4a55e06f3f4c32`); інші документи перенесено з `main`.

Це записи стану на момент передачі. Старі шляхи й описи стану інтеграції всередині оригінальних текстів можуть відрізнятися від поточного стану репозиторію.
