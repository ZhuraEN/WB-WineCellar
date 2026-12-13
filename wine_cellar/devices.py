"""Роли устройств: какой канал Wiren Board за что отвечает.

Назначения хранятся в settings.json, раздел "devices": {роль: "устройство/канал"}; у ролей целого устройства
(зуммер, ИБП) - просто имя устройства. Пустая строка - устройства нет. Подходящие каналы находятся по описанию,
которое драйверы Wiren Board публикуют в /devices/<устройство>/controls/<канал>/meta.
"""

REQUIRED, OPTIONAL = "Обязательные", "Вспомогательные"

# key - поле Inputs/Outputs в control.py; kind - какие каналы подходят (см. score).
ROLES = [
    # --- обязательные: без них охлаждение не ведётся ---
    {"key": "room_temp", "title": "Температура в погребе", "kind": "temperature", "group": REQUIRED},
    {"key": "room_hum", "title": "Влажность в погребе", "kind": "humidity", "group": REQUIRED},
    {"key": "evap_temp", "title": "Температура испарителя", "kind": "temperature", "group": REQUIRED},
    {"key": "compressor", "title": "Реле: питание ККБ", "kind": "relay", "group": REQUIRED},
    {"key": "valve", "title": "Реле: соленоидный клапан", "kind": "relay", "group": REQUIRED},
    {"key": "fan_relay", "title": "Реле: вентилятор", "kind": "relay", "group": REQUIRED},
    # --- вспомогательные: дополняют логику ---
    {"key": "intake_temp", "title": "Обратка (забор воздуха): температура", "kind": "temperature", "group": OPTIONAL,
     "note": "Без него вместо обратки - воздух погреба"},
    {"key": "intake_hum", "title": "Обратка (забор воздуха): влажность", "kind": "humidity", "group": OPTIONAL,
     "note": "Нужна для точки росы обратки, если нет её датчика"},
    {"key": "supply_temp", "title": "Приток (подача воздуха): температура", "kind": "temperature", "group": OPTIONAL,
     "note": "Без него нет догрева при осушении и подстройки вентилятора по притоку"},
    {"key": "supply_hum", "title": "Приток (подача воздуха): влажность", "kind": "humidity", "group": OPTIONAL,
     "note": "Только показания"},
    {"key": "fan_speed", "title": "Скорость вентилятора (0–10 В)", "kind": "level", "group": OPTIONAL,
     "note": "Без него вентилятор только включается и выключается"},
    {"key": "condenser_temp", "title": "Температура конденсатора", "kind": "temperature", "group": OPTIONAL,
     "note": "Проверка пуска и останова компрессора, перегрев"},
    {"key": "crankcase_temp", "title": "Температура картера компрессора", "kind": "temperature", "group": OPTIONAL,
     "note": "Без него подогрев картера - по улице, без запрета пуска по картеру"},
    {"key": "outdoor_temp", "title": "Температура на улице", "kind": "temperature", "group": OPTIONAL,
     "note": "Без него - по онлайн-прогнозу"},
    {"key": "room_dew", "title": "Точка росы в погребе", "kind": "dew", "group": OPTIONAL,
     "note": "Без датчика считается по температуре и влажности"},
    {"key": "intake_dew", "title": "Точка росы обратки", "kind": "dew", "group": OPTIONAL,
     "note": "Без датчика считается по температуре и влажности"},
    {"key": "supply_dew", "title": "Точка росы притока", "kind": "dew", "group": OPTIONAL,
     "note": "Без датчика считается по температуре и влажности"},
    {"key": "heater", "title": "Реле: нагреватель", "kind": "relay", "group": OPTIONAL,
     "note": "Без него обогрева и догрева при осушении нет"},
    {"key": "crankcase", "title": "Реле: подогрев картера", "kind": "relay", "group": OPTIONAL},
    {"key": "nozzles", "title": "Реле: форсунки увлажнения", "kind": "relay", "group": OPTIONAL,
     "note": "Без них увлажнения нет; вентилятор в простое всё равно может поддерживать влажность"},
    {"key": "exhaust", "title": "Реле: вытяжка", "kind": "relay", "group": OPTIONAL, "note": "По CO₂, VOC и лишней влажности"},
    {"key": "leak_input", "title": "Датчик протечки", "kind": "input", "group": OPTIONAL,
     "note": "Протечка - когда вход разомкнут (0)"},
    {"key": "room_co2", "title": "CO₂ в погребе", "kind": "co2", "group": OPTIONAL, "note": "Вытяжка и тревога по CO₂"},
    {"key": "room_voc", "title": "VOC в погребе", "kind": "voc", "group": OPTIONAL, "note": "Вытяжка и тревога по VOC"},
    {"key": "room_motion", "title": "Движение в погребе", "kind": "motion", "group": OPTIONAL, "note": "Посещения на графике"},
    {"key": "room_sound", "title": "Шум в погребе", "kind": "sound", "group": OPTIONAL},
    {"key": "room_illuminance", "title": "Освещённость в погребе", "kind": "lux", "group": OPTIONAL},
    {"key": "buzzer", "title": "Зуммер", "kind": "buzzer", "group": OPTIONAL, "device": True,
     "note": "Сигнал протечки и утечки хладагента"},
    {"key": "ups", "title": "ИБП (сетевое питание)", "kind": "ups", "group": OPTIONAL, "device": True,
     "note": "Остановка без сети и тревога разряда"},
]
BY_KEY = {r["key"]: r for r in ROLES}
REQUIRED_KEYS = [r["key"] for r in ROLES if r["group"] == REQUIRED]
SENSOR_KINDS = {"temperature", "dew", "humidity", "co2", "voc", "motion", "sound", "lux"}
RELAY_KEYS = [r["key"] for r in ROLES if r["kind"] == "relay"]
SENSOR_KEYS = [r["key"] for r in ROLES if r["kind"] in SENSOR_KINDS]

# Пока в settings.json нет раздела "devices", назначен только зуммер и ИБП (первый найденный):
# они есть почти на любом контроллере Wiren Board. Остальное выбирается в меню «Устройства».
DEFAULTS = {"buzzer": "buzzer", "ups": "auto"}

# Свои и служебные устройства в списки не попадают.
HIDDEN_DEVICES = ("wine_cellar", "WineCellar_", "system", "network", "metrics", "hwmon", "wbrules", "alarms", "power_status", "wb-adc",
                  "wb-mqtt-", "wbmqtt", "knx", "wb-cloud")
UPS_PREFIX = "wb_ups"  # «auto» у ИБП - первый ИБП Wiren Board с таким началом имени


def split(address):
    """'устройство/канал' -> (устройство, канал). Имя канала может содержать '/' только после первого."""
    device, _, control = (address or "").partition("/")
    return device, control


def resolve(saved):
    """Назначения: сохранённые, без раздела - DEFAULTS. Возвращает {роль: адрес или ''}."""
    base = dict(DEFAULTS) if saved is None else {}
    for key in BY_KEY:
        value = (saved or {}).get(key, base.get(key, ""))
        base[key] = value if isinstance(value, str) else ""
    return base


def missing_required(mapping):
    return [k for k in REQUIRED_KEYS if not mapping.get(k)]


def clean(form, known=None):
    """Проверка назначений со страницы. known - {адрес: описание} найденных каналов; None - не проверять наличие."""
    if not isinstance(form, dict):
        raise ValueError("Неверные назначения устройств")
    out = {}
    for key, value in form.items():
        if key not in BY_KEY:
            raise ValueError(f"Неизвестная роль: {key}")
        if not isinstance(value, str) or len(value) > 200:
            raise ValueError(f"Неверное устройство для «{BY_KEY[key]['title']}»")
        out[key] = value.strip()
    for key in BY_KEY:
        out.setdefault(key, "")
    lost = missing_required(out)
    if lost:
        raise ValueError("Не выбраны обязательные устройства: " + ", ".join(BY_KEY[k]["title"] for k in lost))
    if out["intake_temp"] and not (out["intake_hum"] or out["intake_dew"]):
        raise ValueError("Для обратки нужна влажность или точка росы: по ним испаритель защищается от лишней влаги")
    used = {}
    for key in RELAY_KEYS + ["fan_speed"]:
        if out[key]:
            if out[key] in used:
                raise ValueError(f"Один канал на две роли: «{BY_KEY[used[out[key]]]['title']}» и «{BY_KEY[key]['title']}»")
            used[out[key]] = key
    return out


# ----- автоопределение -----
def _hint(name, *words):
    name = name.lower()
    return any(w in name for w in words)


def score(kind, control, meta):
    """Насколько канал подходит для вида роли: 0 - не подходит, больше - лучше (наверху списка)."""
    t, units, ro = meta.get("type"), (meta.get("units") or "").lower(), bool(meta.get("readonly"))
    title = control + " " + " ".join(str(v) for v in (meta.get("title") or {}).values())
    if kind in ("temperature", "dew"):
        if not (t == "temperature" or units in ("deg c", "°c")):
            return 0
        dew = _hint(title, "dew", "рос")
        # Точка росы - наверху у ролей точки росы и внизу у обычных температур.
        return (4 if dew else 1) if kind == "dew" else (1 if dew else 3) + ro
    if kind == "humidity":
        if t == "rel_humidity" or "rh" in units:
            return 3
        return 2 if units == "%" and _hint(title, "hum", "влаж") else 0
    if kind == "co2":
        return 3 if t == "concentration" or units == "ppm" or _hint(title, "co2", "co₂") else 0
    if kind == "voc":
        return 3 if units == "ppb" or _hint(title, "voc") else 0
    if kind == "sound":
        return 3 if t == "sound_level" or units in ("db", "dba") else 0
    if kind == "lux":
        return 3 if t == "lux" or units in ("lx", "lux") else 0
    if kind == "motion":
        if _hint(title, "motion", "движ"):
            return 3
        return 1 if t == "value" and not units and ro else 0
    if kind == "relay":
        if t != "switch" or ro:
            return 0
        # Выходы модулей реле (K1…K6) - наверху, прочие выключатели (питание 5 В, зуммер) - ниже.
        return 3 if control[:1] == "K" and control[1:].isdigit() or _hint(title, "relay", "реле") else 1
    if kind == "input":
        return 2 if t == "switch" and ro else 0
    if kind == "level":
        if t == "range" and not ro and float(meta.get("max") or 0) == 100:
            return 3 if _hint(title, "dimm", "level", "уров", "скор", "0-10") else 2
        return 0
    return 0


def hidden(device):
    return device.startswith(HIDDEN_DEVICES)


def catalog(devices):
    """devices: {устройство: {"title": str, "controls": {канал: {"meta": dict, "value": str}}}}.
    Возвращает {роль: [варианты]}, вариант - {"value", "label", "current"}; лучшие наверху."""
    out = {}
    for role in ROLES:
        items = []
        if role.get("device"):
            for device, info in devices.items():
                controls = info.get("controls", {})
                ok = ({"enabled", "frequency", "volume"} <= set(controls) if role["kind"] == "buzzer"
                      else "battery_status" in controls)
                if ok and not hidden(device):
                    items.append((3, {"value": device, "label": info.get("title") or device, "current": ""}))
            if role["kind"] == "ups":
                items.insert(0, (9, {"value": "auto", "label": "Найти автоматически", "current": ""}))
        else:
            for device, info in devices.items():
                if hidden(device):
                    continue
                for control, c in info.get("controls", {}).items():
                    s = score(role["kind"], control, c.get("meta") or {})
                    if s:
                        title = (c.get("meta") or {}).get("title") or {}
                        ctl_title = title.get("ru") or title.get("en") or control
                        items.append((s, {"value": f"{device}/{control}",
                                          "label": f"{info.get('title') or device} → {ctl_title}",
                                          "current": c.get("value", "")}))
        items.sort(key=lambda x: (-x[0], x[1]["label"]))
        out[role["key"]] = [x[1] for x in items]
    return out


SAFE_STOP = ("valve", "compressor", "heater", "nozzles")  # что выключает packaging/wb-winecellar-safe-stop.sh


def saved_mapping(path):
    """Назначения из файла настроек без веб-сервиса: для скрипта безопасной остановки."""
    import json
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f).get("devices")
    except FileNotFoundError:
        saved = None
    return resolve(saved if isinstance(saved, dict) else None)


def ups_device(mapping, values_topics):
    """Имя устройства ИБП по назначению: 'auto' - первое найденное wb_ups*, '' - ИБП не используется."""
    choice = mapping.get("ups", "")
    if choice != "auto":
        return choice or None
    for where in values_topics:
        parts = where.split("/")
        if len(parts) > 2 and parts[2].startswith(UPS_PREFIX) and where.endswith("/controls/battery_status"):
            return parts[2]
    return None


if __name__ == "__main__":
    # python3 -m wine_cellar.devices safe-stop - топики реле, которые выключаются после остановки управления.
    import sys

    from . import data_file
    if sys.argv[1:] != ["safe-stop"]:
        raise SystemExit("использование: python3 -m wine_cellar.devices safe-stop")
    mapping = saved_mapping(data_file("settings.json", "WINE_CELLAR_SETTINGS"))
    for role in SAFE_STOP:
        if mapping.get(role):
            device, control = split(mapping[role])
            print(f"/devices/{device}/controls/{control}/on\t{BY_KEY[role]['title']}")
