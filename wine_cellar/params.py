"""Тонкие параметры установки, которые можно менять со страницы.

Значения по умолчанию берутся из логики управления и сервиса, поэтому без сохранённых параметров поведение
прежнее. Границы не дают ввести то, что может навредить оборудованию: например, паузу между пусками
компрессора короче трёх минут или защиту испарителя от заморозки выше 2 °C.
"""
from . import control as c

GROUPS = ["Охлаждение и компрессор", "Вентилятор", "Осушение", "Увлажнение", "Защиты", "Сетевое питание (ИБП)", "Вытяжка", "Тревоги и сводка", "Погода снаружи"]


def _p(key, group, title, unit, low, high, step, note="", default=None, requires=None):
    value = getattr(c, key) if default is None else default
    return {"key": key, "group": group, "title": title, "unit": unit, "min": low, "max": high, "step": step,
            "default": float(value), "note": note, "kind": "number", "requires": requires}


def _switch(key, group, title, note=""):
    """Включено (1) или выключено (0)."""
    return {**_p(key, group, title, "", 0, 1, 1, note), "kind": "switch"}


PARAMS = [
    _p("COOLING_MIN_ON_SEC", GROUPS[0], "Минимальная работа компрессора", "с", 60, 900, 10),
    _p("COOLING_MIN_OFF_SEC", GROUPS[0], "Минимальная пауза между пусками", "с", 180, 1800, 10, "Защита от частых пусков"),
    _p("COMPRESSOR_STARTUP_DELAY_SEC", GROUPS[0], "Открытие клапана после пуска", "с", 0, 120, 5),
    _switch("OUTDOOR_POWER_OFF_IN_IDLE", GROUPS[0], "Отключать питание ККБ в простое",
            "Откл — питание ККБ остаётся включённым, охлаждение пускает клапан"),
    _p("EFFECTIVE_TEMP_ROOM_WEIGHT", GROUPS[0], "Доля погреба в расчётной температуре", "", 0.5, 1, 0.05, "Остальное — обратка. 1 — только погреб"),
    _p("COOL_FAN_MIN", GROUPS[0], "Вентилятор при охлаждении, не ниже", "%", 10, 100, 1, "Выше — меньше сушит воздух"),
    _p("COOL_SUPPLY_MIN_MARGIN", GROUPS[0], "Приток выше точки росы, не менее", "°C", 0, 6, 0.1, "Ниже — вентилятор разгоняется, меньше сушит"),
    _p("COOL_SUPPLY_BAND", GROUPS[0], "Зона без изменения скорости", "°C", 0.5, 6, 0.1, "Выше неё — вентилятор замедляется"),
    _p("EVAP_FAN_STEP", GROUPS[1], "Шаг изменения скорости", "%", 0.5, 10, 0.5, "Каждые 5 секунд"),
    _p("EVAP_FAN_MIN", GROUPS[1], "Скорость при осушении, не ниже", "%", 5, 60, 1),
    _p("HEATING_FAN_SPEED", GROUPS[1], "Скорость при обогреве", "%", 10, 100, 1),
    _p("DEHUM_EVAP_MIN_TEMP", GROUPS[2], "Испаритель, не ниже", "°C", 0, 5, 0.1, "Защита от намерзания"),
    _p("DEHUM_DEW_MARGIN", GROUPS[2], "Испаритель ниже точки росы на", "°C", 0.5, 6, 0.1),
    _p("DEHUM_MIN_SUPPLY_TEMP", GROUPS[2], "Приток, не ниже", "°C", 5, 14, 0.1, "Ниже включается ТЭН"),
    _p("DEHUM_REHEAT_HYST", GROUPS[2], "Гистерезис подогрева", "°C", 0.2, 3, 0.1),
    _p("DEHUM_PURGE_TRIGGER_MIN", GROUPS[2], "Продувка испарителя через", "мин", 1, 30, 0.5),
    _p("DEHUM_PURGE_DURATION_SEC", GROUPS[2], "Длительность продувки", "с", 10, 600, 5),
    _p("DEHUM_PURGE_FAN_SPEED", GROUPS[2], "Скорость вентилятора при продувке", "%", 10, 100, 1),
    _switch("COOL_EARLY_HUMIDIFY_ON", GROUPS[3], "Раннее увлажнение при охлаждении", "С падения влажности на 1 % ниже уставки"),
    _switch("IDLE_HUM_FAN_ON", GROUPS[3], "Поддержание влажности в простое", "Вентилятор возвращает влагу с испарителя, с падения на 1 %"),
    _p("IDLE_HUM_FAN_SPEED", GROUPS[3], "Скорость вентилятора в простое", "%", 10, 100, 1, requires="IDLE_HUM_FAN_ON"),
    _switch("HUM_NEAR_FAN_ON", GROUPS[3], "Плавный подход к уставке", "Последние 2 % вентилятор замедляется"),
    _p("HUM_NEAR_FAN_SPEED", GROUPS[3], "Скорость вентилятора у уставки", "%", 30, 100, 1, "Ниже — больше воды стекает в поддон",
       requires="HUM_NEAR_FAN_ON"),
    _p("EVAP_MIN_TEMP", GROUPS[4], "Защита испарителя от заморозки", "°C", -3, 2, 0.1, "Компрессор останавливается"),
    _p("CRANKCASE_HEAT_OUTDOOR_TEMP", GROUPS[4], "Подогрев картера по улице: включается ниже", "°C", -10, 25, 0.5,
       "Пока нет датчика картера: компрессор стоит, на улице холоднее. Выключается на 2 °C выше"),
    _p("CRANKCASE_HEAT_ON_TEMP", GROUPS[4], "Подогрев картера включается ниже", "°C", 0, 15, 0.5, "С датчиком картера"),
    _p("CRANKCASE_HEAT_OFF_TEMP", GROUPS[4], "Подогрев картера выключается выше", "°C", 5, 30, 0.5, "С датчиком картера"),
    _p("CRANKCASE_MIN_COMPRESSOR_START_TEMP", GROUPS[4], "Пуск компрессора при картере не ниже", "°C", -15, 15, 0.5, "С датчиком картера"),
    _switch("OUTDOOR_COLD_BLOCK_ON", GROUPS[4], "Запрет пуска компрессора в мороз", "По уличному датчику или онлайн-прогнозу"),
    _p("OUTDOOR_MIN_COMPRESSOR_START_TEMP", GROUPS[4], "Пуск компрессора при наружной температуре не ниже", "°C", -40, 15, 1,
       "Порог — из паспорта наружного блока. По уличному датчику, без него — по прогнозу", requires="OUTDOOR_COLD_BLOCK_ON"),
    _p("CONDENSER_CHECK_MIN", GROUPS[4], "Проверка компрессора по конденсатору через", "мин", 2, 15, 0.5,
       "После открытия и после закрытия клапана"),
    _p("CONDENSER_RUN_RISE", GROUPS[4], "Тревога «не запустился»: конденсатор нагрелся меньше", "°C", 2, 20, 0.5,
       "Или он горячее улицы на 20 °C — тогда работает"),
    _p("CONDENSER_STOP_DROP", GROUPS[4], "Тревога «не остановился»: конденсатор остыл меньше", "°C", 2, 20, 0.5,
       "Питание ККБ снимается до следующего пуска"),
    _p("CONDENSER_MAX_TEMP", GROUPS[4], "Тревога: перегрев конденсатора выше", "°C", 35, 75, 1),
    _p("SENSOR_FAULT_SEC", GROUPS[4], "Тревога «нет данных датчиков» через", "с", 30, 900, 10),
    _p("NO_COOLING_EVAP_TEMP", GROUPS[4], "Тревога «нет холода»: испаритель не ниже", "°C", 5, 20, 0.5),
    _p("NO_COOLING_MIN", GROUPS[4], "Тревога «нет холода» через", "мин", 3, 60, 1),
    _p("REFRIGERANT_FAULT_MIN", GROUPS[4], "Тревога «мало холода» через", "мин", 5, 60, 1),
    _p("REFRIGERANT_FAULT_FAN_MARGIN", GROUPS[4], "«Мало холода»: вентилятор у минимума в пределах", "%", 0, 10, 0.5),
    _p("UPS_INPUT_MIN_V", GROUPS[5], "Сети нет, если вход ИБП ниже", "В", 10, 23, 0.5, "Или ИБП работает от батареи", default=20),
    _p("UPS_LOSS_DELAY_S", GROUPS[5], "Остановка без сети через", "с", 0, 120, 1, default=5),
    _p("UPS_RETURN_DELAY_S", GROUPS[5], "Пуск после возвращения сети через", "с", 10, 1800, 10, "Сеть без перерывов", default=60),
    _p("UPS_LOW_BATTERY", GROUPS[5], "Тревога: заряд ИБП ниже", "%", 5, 90, 1, default=30),
    _p("CO2_EXHAUST_THRESHOLD", GROUPS[6], "Вытяжка при CO₂ выше", "ppm", 600, 5000, 10),
    _p("VOC_EXHAUST_THRESHOLD", GROUPS[6], "Вытяжка при VOC выше", "ppb", 100, 5000, 10),
    _p("ALARM_TEMP_MIN", GROUPS[7], "Температура ниже", "°C", 0, 20, 0.5, default=10),
    _p("ALARM_TEMP_MAX", GROUPS[7], "Температура выше", "°C", 5, 30, 0.5, default=16),
    _p("ALARM_HUM_MIN", GROUPS[7], "Влажность ниже", "%", 20, 90, 1, default=60),
    _p("ALARM_HUM_MAX", GROUPS[7], "Влажность выше", "%", 40, 100, 1, default=80),
    _p("ALARM_CO2", GROUPS[7], "CO₂ выше", "ppm", 600, 5000, 10, default=1200),
    _p("ALARM_VOC", GROUPS[7], "VOC выше", "ppb", 100, 5000, 10, default=800),
    _p("SUMMARY_HOUR", GROUPS[7], "Суточная сводка в Telegram", "ч", 0, 23, 1, default=10),
    _p("WEATHER_LAT", GROUPS[8], "Широта погреба", "°", -90, 90, 0.000001, "0 и 0 — погода не запрашивается", default=0),
    _p("WEATHER_LON", GROUPS[8], "Долгота погреба", "°", -180, 180, 0.000001, "Например, 55.751244 и 37.618423", default=0),
    _p("WEATHER_INTERVAL_MIN", GROUPS[8], "Обновлять прогноз каждые", "мин", 5, 120, 1, default=10),
]
BY_KEY = {p["key"]: p for p in PARAMS}
DEFAULTS = {p["key"]: p["default"] for p in PARAMS}
# Пары, где первое значение должно быть меньше второго.
ORDERED = [("CRANKCASE_HEAT_ON_TEMP", "CRANKCASE_HEAT_OFF_TEMP", "Подогрев картера должен включаться ниже, чем выключаться"),
           ("EVAP_MIN_TEMP", "DEHUM_EVAP_MIN_TEMP", "Нижняя граница испарителя при осушении должна быть выше защиты от заморозки"),
           ("ALARM_TEMP_MIN", "ALARM_TEMP_MAX", "Нижняя граница тревоги по температуре должна быть ниже верхней"),
           ("ALARM_HUM_MIN", "ALARM_HUM_MAX", "Нижняя граница тревоги по влажности должна быть ниже верхней")]


def effective(saved):
    return {**DEFAULTS, **{k: v for k, v in (saved or {}).items() if k in BY_KEY}}


def clean(form):
    """Проверяет параметры. Возвращает только отличающиеся от значений по умолчанию."""
    if not isinstance(form, dict):
        raise ValueError("Неверные параметры")
    values = dict(DEFAULTS)
    for key, raw in form.items():
        meta = BY_KEY.get(key)
        if meta is None:
            raise ValueError("Неизвестный параметр")
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"«{meta['title']}»: нужно число") from None
        if value != value or not meta["min"] <= value <= meta["max"]:
            raise ValueError(f"«{meta['title']}»: допустимо {meta['min']:g}…{meta['max']:g}".replace(".", ","))
        if meta["kind"] == "switch" and value not in (0, 1):
            raise ValueError(f"«{meta['title']}»: только включено или выключено")
        values[key] = value
    for low, high, text in ORDERED:
        if values[low] >= values[high]:
            raise ValueError(text)
    if values["EVAP_FAN_MIN"] > values["COOL_FAN_MIN"]:
        raise ValueError("Скорость при охлаждении не может быть ниже самой низкой скорости вентилятора")
    if values["SUMMARY_HOUR"] != int(values["SUMMARY_HOUR"]):
        raise ValueError("Час сводки должен быть целым")
    return {k: v for k, v in values.items() if v != DEFAULTS[k]}


def schema():
    return {"groups": GROUPS, "params": PARAMS}
