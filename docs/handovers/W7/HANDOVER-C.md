# Передача W7-C

Авторка: Діана. Reviewer: Аня. Наступна власниця ролі C: Аня. Гілка `diana/w7-C`, ціль PR — `main`.

Симуляцію батареї виконує `core.simulate_battery`, яка приймає профіль навантаження `LoadProfile`, тариф `Tariff`, специфікацію `BatterySpec` (W7-A), детерміновану порогову політику `DispatchPolicy` та опційний профіль генерації `generation`.

Порогова політика заряджає батарею при тарифі `<= charge_below_rate` і розряджає на покриття чистого навантаження при тарифі `>= discharge_above_rate`, не претендуючи на глобальну оптимальність. Усі розрахунки ведуться у точних дробах `Fraction`. Результат повертається у `DispatchResult`: часові ряди `BatteryResult` (`soc_kwh` довжини `N + 1`, `charge_kw`, `discharge_kw`) для графіків ролей D/E, підсумковий баланс `EnergyFlows` та `net_savings_uah` з урахуванням вартості відновлення кінцевого `SOC`.

| Ситуація | Поведінка симуляції | Результат / Виняток |
| :--- | :--- | :--- |
| Низький тариф (`<= charge_below_rate`) | Заряд до межі `charge_kw` та `capacity_kwh` з ККД `eta_charge` | `charge_kw >= 0`, `discharge_kw == 0` |
| Високий тариф (`>= discharge_above_rate`) | Розряд на покриття навантаження до межі `discharge_kw` та `SOC` з ККД `eta_discharge` | `discharge_kw >= 0`, `charge_kw == 0` |
| Проміжний тариф або нульовий `load` | Режим очікування, без генерації енергії з повітря | `charge_kw == 0`, `discharge_kw == 0` |
| Надлишок сонячної генерації (`generation > load`) | Надлишок спрямовується в мережу без розряду батареї | `grid_export_kwh > 0`, `discharge_kw == 0` |
| Спустошення батареї (`terminal SOC < initial SOC`) | Віднімається вартість поповнення `SOC` за ціною заряджання | Чесний `net_savings_uah` без фейкової економії |
| Некоректні пороги політики або різна сітка `generation` | Відхилення вхідних параметрів до початку розрахунку | `ValidationError` |

## Перевірка

```sh
python -m unittest tests/test_core_w7.py -v
python -m unittest discover -s tests -v
```