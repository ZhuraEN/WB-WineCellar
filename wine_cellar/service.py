"""Сервис управления климатом: заменяет правила wb-rules, логика в control.py.

Читает датчики из MQTT, раз в 5 секунд считает цикл и пишет реле через /on. Публикует устройство
«Винный погреб» (wine_cellar): измерения, состояния и уставки.

Падение сервиса закрывают systemd (перезапуск и сторожевой таймер) и packaging/wb-winecellar-safe-stop.sh,
который выключает компрессор, тэн и клапаны после любой остановки.
"""
import json
import logging
import math
import os
import queue
import signal
import socket
import sqlite3
import threading
import time
from datetime import datetime

from . import data_file
from . import devices as roles
from . import params as tunables
from . import weather
from .control import CONTROL_INTERVAL_S, TUNABLE, CellarController, Inputs
from .web import HISTORY_DB, SETTINGS_FILE, telegram_send

log = logging.getLogger("wb-winecellar")

DEVICE = "wine_cellar"
DRIVER = "wb-winecellar"
STATE_FILE = data_file("control_state.json", "WINE_CELLAR_STATE")
MQTT_HOST = os.environ.get("WINE_CELLAR_MQTT_HOST", "127.0.0.1")
MQTT_PORT = int(os.environ.get("WINE_CELLAR_MQTT_PORT", "1883"))
STATE_SAVE_S = 30
SETTINGS_RELOAD_S = 30
MQTT_LOST_EXIT_S = 120
STARTUP_WAIT_S = 20
# При пропадании сети роутер часто тоже без питания: сообщение ждёт связи до трёх часов.
TELEGRAM_RETRY_FOR_S = 3 * 3600
TELEGRAM_RETRY_S = 60
TELEGRAM_LATE_S = 120
FAN_WRITE_TOLERANCE = 0.5

# Какой канал за что отвечает - в settings.json (раздел "devices"), роли описаны в devices.py.
OUTDOOR_VALID = (-50.0, 60.0)
UPS_CONTROLS = ("battery_status", "input_voltage", "battery_charge_level")
# Ячейки показаний необязательных датчиков: без датчика ячейка убирается из устройства, чтобы не висело старое.
CELL_SENSOR = {"CrankcaseTemp": "crankcase_temp", "CondenserTemp": "condenser_temp",
               "IntakeTemp": "intake_temp", "IntakeHum": "intake_temp", "IntakeDewPoint": "intake_temp",
               "SupplyTemp": "supply_temp", "SupplyHum": "supply_temp", "SupplyDewPoint": "supply_temp"}
BUZZER_CONTROLS = ("enabled", "frequency", "volume")
UPS_ON_BATTERY = {2, 3}  # battery_status: разряжается, полностью разряжена

# Настройки: значение по умолчанию и допустимые границы те же, что в правилах.
SETTINGS = {
    "TargetTemp": {"default": 12.5, "min": 10, "max": 16, "precision": 0.1, "units": "deg C", "order": 2, "title": "Уставка температуры"},
    "TempHysteresis": {"default": 0.5, "min": 0.1, "max": 3.0, "precision": 0.1, "units": "deg C", "order": 3, "title": "Гистерезис температуры (полуширина, ±)"},
    "TargetHum": {"default": 70, "min": 60, "max": 80, "precision": 1, "units": "%", "order": 4, "title": "Уставка влажности"},
    "HumHysteresis": {"default": 3.0, "min": 1.0, "max": 15.0, "precision": 0.5, "units": "%", "order": 5, "title": "Гистерезис влажности (полуширина, ±)"},
}
# Только для чтения: (порядок, тип, единицы, точность, название)
READONLY = {
    "Status": (6, "text", None, None, "Термостат"), "Fan010": (7, "value", "%", 1, "Текущая скорость вентилятора"),
    "RoomTemp": (10, "value", "deg C", 0.1, "Погреб: температура"), "RoomHum": (11, "value", "%", 1, "Погреб: влажность"),
    "RoomDewPoint": (12, "value", "deg C", 0.1, "Погреб: точка росы"), "RoomCO2": (13, "value", "ppm", 1, "Погреб: CO2"),
    "RoomVOC": (14, "value", "ppb", 1, "Погреб: качество воздуха (VOC)"), "RoomSound": (15, "value", "dB", 1, "Погреб: уровень шума"),
    "RoomIlluminance": (16, "value", "lux", 1, "Погреб: освещенность"), "RoomMotion": (17, "value", None, 0.01, "Погреб: датчик движения"),
    "IntakeTemp": (20, "value", "deg C", 0.1, "Обратка (из помещения): температура"), "IntakeHum": (21, "value", "%", 1, "Обратка (из помещения): влажность"),
    "IntakeDewPoint": (22, "value", "deg C", 0.1, "Обратка (из помещения): точка росы"), "EvapTemp": (25, "value", "deg C", 0.1, "Испаритель: температура"),
    "CrankcaseTemp": (26, "value", "deg C", 0.1, "Картер компрессора: температура"),
    "CondenserTemp": (27, "value", "deg C", 0.1, "Конденсатор наружного блока: температура"), "SupplyTemp": (30, "value", "deg C", 0.1, "Приток (в помещение): температура"),
    "SupplyHum": (31, "value", "%", 1, "Приток (в помещение): влажность"), "SupplyDewPoint": (32, "value", "deg C", 0.1, "Приток (в помещение): точка росы"),
    "CoolingActive": (40, "switch", None, None, "Охлаждение активно"), "HeatingActive": (41, "switch", None, None, "Обогрев активен"),
    "Humidifying": (42, "switch", None, None, "Увлажнение активно"), "Dehumidifying": (43, "switch", None, None, "Осушение активно"),
    "IdleActive": (44, "switch", None, None, "Простой (ожидание)"), "PurgeActive": (45, "switch", None, None, "Продувка испарителя активна"),
    "FreezeProtect": (46, "switch", None, None, "Защита от заморозки испарителя"), "LeakDetected": (47, "switch", None, None, "Протечка (поддон внутреннего блока)"),
    "RefrigerantFault": (48, "switch", None, None, "Авария: недостаточная холодопроизводительность"), "NoCoolingFault": (49, "switch", None, None, "Авария: ККБ включен, а холода нет"),
    "OutdoorUnit": (50, "switch", None, None, "ККБ: компрессор работает"), "ValveRelay": (51, "switch", None, None, "Реле: клапан охлаждения"),
    "HeaterRelay": (52, "switch", None, None, "Реле: нагреватель"), "NozzlesRelay": (53, "switch", None, None, "Реле: клапан увлажнения"),
    "FanRelay": (54, "switch", None, None, "Реле: пуск вентилятора"), "Crankcase": (55, "switch", None, None, "Реле: подогрев картера"),
    "ExhaustRelay": (56, "switch", None, None, "Реле: вытяжка"), "SensorFault": (59, "switch", None, None, "Авария: нет данных датчиков"),
    "MainsLost": (60, "switch", None, None, "Нет сетевого питания (по ИБП)"), "UpsCharge": (61, "value", "%", 1, "ИБП: заряд батареи"),
    "UpsLowBattery": (62, "switch", None, None, "ИБП: низкий заряд"),
    "OutdoorColdBlock": (63, "switch", None, None, "Холодно снаружи: пуск компрессора запрещён"),
    "StartupLeftSec": (64, "value", "s", 1, "Пуск ККБ: до открытия клапана"),
    "CompressorWaitSec": (65, "value", "s", 1, "Пауза перед пуском ККБ: осталось"),
    "CompressorHoldSec": (66, "value", "s", 1, "Минимальная работа ККБ: осталось"),
    "PurgeLeftSec": (67, "value", "s", 1, "Продувка испарителя: осталось"),
    "MainsReturnSec": (68, "value", "s", 1, "Сеть вернулась: пуск через"),
    "EarlyHumidifying": (69, "switch", None, None, "Раннее увлажнение при охлаждении"),
    "IdleHumFan": (70, "switch", None, None, "Поддержание влажности в простое: вентилятор"),
    "OutdoorPowerOffInIdle": (71, "switch", None, None, "Отключать питание ККБ в простое"),
    "CompressorNoStartFault": (72, "switch", None, None, "Авария: компрессор не запустился (конденсатор не греется)"),
    "CompressorNoStopFault": (73, "switch", None, None, "Авария: компрессор не остановился (конденсатор не остывает)"),
    "CondenserOverheat": (74, "switch", None, None, "Авария: перегрев конденсатора"),
}
# Тревоги те же, что были в alarms.conf. delay - сколько условие должно держаться.
ALARMS = [
    {"cell": "RoomTemp", "min": 10, "max": 16, "delay": 0, "on": "Температура вне диапазона {}", "off": "Температура в норме"},
    {"cell": "RoomHum", "min": 60, "max": 80, "delay": 0, "on": "Влажность вне диапазона {}", "off": "Влажность в норме"},
    {"cell": "LeakDetected", "flag": True, "delay": 3, "on": "Обнаружена протечка", "off": "Протечка устранена"},
    {"cell": "FreezeProtect", "flag": True, "delay": 3, "on": "Активирована защита от заморозки", "off": "Угроза заморозки отсутствует"},
    {"cell": "RoomCO2", "max": 1200, "delay": 3, "on": "Превышен уровень CO2 {}", "off": "Уровень СО2 в норме"},
    {"cell": "RoomVOC", "max": 800, "delay": 3, "on": "Уровень VOC превышен {}", "off": "Уровень VOC в норме"},
    {"cell": "RefrigerantFault", "flag": True, "delay": 3, "on": "Холодопроизводительность ККБ недостаточна", "off": "Холодопроизводительность ККБ в норме"},
    {"cell": "NoCoolingFault", "flag": True, "delay": 3, "on": "ККБ включен, а холода нет, испаритель {}°C", "off": "Охлаждение восстановилось", "show": "EvapTemp"},
    {"cell": "CompressorNoStartFault", "flag": True, "delay": 3, "on": "Клапан открыт, а компрессор не работает: конденсатор {}°C, не греется", "off": "Компрессор работает", "show": "CondenserTemp"},
    {"cell": "CompressorNoStopFault", "flag": True, "delay": 0, "on": "Клапан закрыт, а компрессор не остановился: конденсатор {}°C, не остывает. Питание ККБ снято", "off": "Компрессор запускается нормально", "show": "CondenserTemp"},
    {"cell": "CondenserOverheat", "flag": True, "delay": 60, "on": "Перегрев конденсатора: {}°C", "off": "Температура конденсатора в норме", "show": "CondenserTemp"},
    {"cell": "SensorFault", "flag": True, "delay": 3, "on": "Нет данных датчиков, управление по ним остановлено", "off": "Данные датчиков восстановились"},
    {"cell": "SystemEnabled", "flag": False, "delay": 0, "on": "Кондиционер выключен", "off": "Кондиционер включен"},
    {"cell": "MainsLost", "flag": True, "delay": 0, "on": "Нет сетевого питания, установка остановлена, ИБП заряжен на {}%", "off": "Сетевое питание есть, установка работает", "show": "UpsCharge"},
    {"cell": "OutdoorColdBlock", "flag": True, "delay": 60, "on": "Компрессор не запускается: на улице слишком холодно", "off": "Компрессор снова может запускаться"},
    {"cell": "UpsLowBattery", "flag": True, "delay": 0, "on": "Заряд ИБП {}%, контроллер скоро выключится", "off": "Заряд ИБП восстановлен", "show": "UpsCharge"},
]


# Границы тревог, которые меняются на странице «Параметры».
ALARM_LIMITS = {("RoomTemp", "min"): "ALARM_TEMP_MIN", ("RoomTemp", "max"): "ALARM_TEMP_MAX", ("RoomHum", "min"): "ALARM_HUM_MIN",
                ("RoomHum", "max"): "ALARM_HUM_MAX", ("RoomCO2", "max"): "ALARM_CO2", ("RoomVOC", "max"): "ALARM_VOC"}


def topic(device, control):
    return f"/devices/{device}/controls/{control}"


def number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def to_bool(text):
    return {"1": True, "0": False, "true": True, "false": False}.get(text)


def dew_point(temp, hum):
    """Точка росы по Магнусу - когда отдельного датчика точки росы нет."""
    if temp is None or hum is None or not 0 < hum <= 100:
        return None
    a, b = 17.62, 243.12
    gamma = math.log(hum / 100) + a * temp / (b + temp)
    return round(b * gamma / (a - gamma), 2)


def format_value(name, value):
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, str):
        return value
    meta = SETTINGS.get(name) or {}
    precision = meta.get("precision")
    if precision is None and name in READONLY:
        precision = READONLY[name][3]
    if precision:
        value = round(value / precision) * precision
        digits = max(0, len(f"{precision:g}".split(".")[1]) if "." in f"{precision:g}" else 0)
        return f"{value:.{digits}f}"
    return f"{value:g}"


class AlarmMonitor:
    """Следит за ячейками и возвращает сообщения. Активная при запуске тревога повторно не отправляется."""

    def __init__(self):
        self.state = {}
        self.limits = {}

    def limit(self, alarm, side):
        key = ALARM_LIMITS.get((alarm["cell"], side))
        return self.limits.get(key, alarm[side]) if key else alarm[side]

    def _violated(self, alarm, cells):
        raw = cells.get(alarm["cell"])
        if raw is None:
            return None
        if "flag" in alarm:
            return bool(raw) == alarm["flag"]
        value = number(raw)
        if value is None:
            return None
        return ("min" in alarm and value < self.limit(alarm, "min")) or ("max" in alarm and value > self.limit(alarm, "max"))

    def check(self, cells, now_s):
        messages = []
        for alarm in ALARMS:
            violated = self._violated(alarm, cells)
            if violated is None:
                continue
            st = self.state.setdefault(alarm["cell"], {"active": None, "since": None})
            if st["active"] is None:
                st["active"] = violated  # первое наблюдение после запуска, уведомления нет
                continue
            if violated and not st["active"]:
                st["since"] = st["since"] if st["since"] is not None else now_s
                if now_s - st["since"] >= alarm["delay"]:
                    st["active"], st["since"] = True, None
                    shown = cells.get(alarm.get("show", alarm["cell"]), "")
                    messages.append("⚠ " + alarm["on"].replace("{}", format_value(alarm.get("show", alarm["cell"]), shown) if shown != "" else ""))
            elif not violated:
                st["since"] = None
                if st["active"]:
                    st["active"] = False
                    messages.append("✅ " + alarm["off"])
        return messages


class Notifier(threading.Thread):
    """Telegram в своём потоке: сеть не должна задерживать цикл управления."""

    def __init__(self, get_config, sender=telegram_send):
        super().__init__(daemon=True)
        self.get_config, self.sender = get_config, sender
        self.queue = queue.Queue(maxsize=100)

    def send(self, text):
        try:
            self.queue.put_nowait((text, time.time()))
        except queue.Full:
            log.warning("очередь уведомлений заполнена, сообщение потеряно: %s", text)

    def run(self):
        while True:
            text, at = self.queue.get()
            attempt = 0
            while True:
                cfg = self.get_config()
                if not cfg.get("enabled", True):
                    log.info("уведомления выключены, не отправлено: %s", text)
                    break
                # Задержанное сообщение получает время события, иначе кажется, что всё случилось сейчас.
                late = time.time() - at >= TELEGRAM_LATE_S
                error = self.sender(cfg, text + time.strftime(" (в %H:%M)", time.localtime(at)) if late else text)
                if error is None:
                    log.info("Telegram: отправлено: %s", text)
                    break
                attempt += 1
                if attempt == 1 or attempt % 10 == 0:
                    log.warning("Telegram, попытка %d: %s", attempt, error)
                if time.time() - at >= TELEGRAM_RETRY_FOR_S:
                    log.error("Telegram: не отправлено за %d ч: %s", TELEGRAM_RETRY_FOR_S // 3600, text)
                    break
                time.sleep(TELEGRAM_RETRY_S)


def daily_averages(db_path=HISTORY_DB, hours=24):
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        since = (int(time.time()) - hours * 3600) * 1000
        out = []
        for control in ("RoomTemp", "RoomHum"):
            out.append(db.execute("""SELECT AVG(CAST(data.value AS REAL)) FROM data JOIN channels ON data.channel=channels.int_id
                WHERE channels.device=? AND channels.control=? AND data.timestamp>=? AND CAST(data.value AS REAL)>0.5""",
                                  (DEVICE, control, since)).fetchone()[0])
        return out
    finally:
        db.close()


class Controller:
    """Один цикл без сети и таймеров: bus - объект с publish(topic, payload, retain)."""

    def __init__(self, bus, values, state_path=STATE_FILE, notify=None, buzzer_off_later=None):
        self.bus, self.values, self.state_path = bus, values, state_path
        self.ctl = CellarController()
        self.notify = notify or (lambda text: None)
        self.buzzer_off_later = buzzer_off_later or (lambda ms: None)
        self.settings = {}
        self.enabled = True
        self.alarms = AlarmMonitor()
        self.saved_at = 0
        self.last_tick_ms = None
        self.cells = {}
        self.pending_events = []
        self.params = dict(tunables.DEFAULTS)
        self.params_seen = None
        self.outdoor = lambda: None  # наружная температура из онлайн-прогноза
        self.mains_ok = None  # подтверждённое состояние сети; None - ИБП не найден
        self.mains_change = None  # (новое состояние, с какого момента наблюдается)
        self.mapping = roles.resolve(None)
        self.devices_seen = object()  # ни с чем не совпадает: первое чтение настроек применяется
        self.unconfigured = roles.missing_required(self.mapping)

    # ----- назначения устройств -----
    def addr(self, role):
        """(устройство, канал) для роли или None, если устройство не назначено."""
        value = self.mapping.get(role)
        return roles.split(value) if value and not roles.BY_KEY[role].get("device") else None

    def read(self, role):
        where = self.addr(role)
        return number(self.values.get(topic(*where))) if where else None

    def topics(self):
        """Что слушать в MQTT при текущих назначениях."""
        out = {topic(*self.addr(k)) for k in roles.BY_KEY if self.addr(k)}
        if self.mapping.get("buzzer"):
            out.add(topic(self.mapping["buzzer"], "enabled"))
        ups = self.mapping.get("ups")
        if ups:
            out |= {topic("+" if ups == "auto" else ups, name) for name in UPS_CONTROLS}
        return out

    def apply_devices(self, saved):
        """Назначения со страницы. Реле, снятое с роли, выключается. Возвращает True, если что-то изменилось."""
        if saved == self.devices_seen:
            return False
        self.devices_seen = None if saved is None else dict(saved)
        new = roles.resolve(saved)
        if new == self.mapping:
            return False
        old, kept = self.mapping, {new[k] for k in roles.RELAY_KEYS if new[k]}
        for key in roles.RELAY_KEYS:
            if old[key] and old[key] not in kept and to_bool(self.values.get(topic(*roles.split(old[key])))):
                self.bus.publish(topic(*roles.split(old[key])) + "/on", "0", False)
        changed = [k for k in new if new[k] != old.get(k)]
        self.mapping = new
        self.unconfigured = roles.missing_required(new)
        log.info("устройства: %s", ", ".join(f"{k} {old.get(k) or '-'} → {new[k] or '-'}" for k in changed))
        if self.unconfigured:
            log.warning("не назначены обязательные устройства: %s", ", ".join(self.unconfigured))
        return True

    def apply_params(self, saved):
        """Параметры со страницы. Неверные не применяются: управление остаётся на прежних."""
        if saved == self.params_seen:
            return False
        self.params_seen = dict(saved)
        try:
            tunables.clean(saved)
        except ValueError as exc:
            log.warning("параметры не применены: %s", exc)
            return False
        values = tunables.effective(saved)
        changed = {k: (self.params[k], v) for k, v in values.items() if self.params[k] != v}
        if not changed:
            return False
        self.params = values
        self.ctl.set_params({k: v for k, v in values.items() if k in TUNABLE})
        self.alarms.limits = {k: v for k, v in values.items() if k.startswith("ALARM_")}
        log.info("параметры: %s", ", ".join(f"{k} {a:g} → {b:g}" for k, (a, b) in changed.items()))
        return True

    # ----- настройки -----
    def load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return False
        except (OSError, ValueError) as exc:
            log.error("файл состояния не прочитан: %s", exc)
            return False
        self.settings = {k: float(v) for k, v in data.get("settings", {}).items() if k in SETTINGS}
        self.enabled = bool(data.get("enabled", True))
        ctl = data.get("controller", {})
        self.ctl.evap_fan_speed = float(ctl.get("evap_fan_speed", self.ctl.evap_fan_speed))
        last = ctl.get("last_tick_ms") or 0
        # После остановки реле выключены защитой, поэтому пауза простоя считается от последнего цикла.
        self.ctl.compressor_change_ms = last if ctl.get("compressor_state") else ctl.get("compressor_change_ms", 0)
        return True

    def adopt_retained(self):
        """При первом запуске берёт уставки, которые оставили правила."""
        for name in SETTINGS:
            if name not in self.settings:
                value = number(self.values.get(topic(DEVICE, name)))
                self.settings[name] = value if value is not None and SETTINGS[name]["min"] <= value <= SETTINGS[name]["max"] else float(SETTINGS[name]["default"])
        retained = to_bool(self.values.get(topic(DEVICE, "SystemEnabled")))
        if retained is not None:
            self.enabled = retained

    def save_state(self, now_s=None):
        data = {"settings": self.settings, "enabled": self.enabled,
                "controller": {"evap_fan_speed": self.ctl.evap_fan_speed, "compressor_state": self.ctl.compressor_state,
                               "compressor_change_ms": self.ctl.compressor_change_ms, "last_tick_ms": self.last_tick_ms}}
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.state_path)
        self.saved_at = now_s or time.time()

    def handle_command(self, control, payload):
        """Запись настройки со страницы или из интерфейса Wiren Board через /on."""
        if control == "SystemEnabled":
            value = to_bool(payload)
            if value is None:
                log.warning("неверное значение SystemEnabled: %r", payload)
                return False
            self.enabled = value
            self.bus.publish(topic(DEVICE, control), format_value(control, value), True)
        elif control in SETTINGS:
            value, meta = number(payload), SETTINGS[control]
            if value is None or not meta["min"] <= value <= meta["max"]:
                log.warning("неверное значение %s: %r", control, payload)
                self.bus.publish(topic(DEVICE, control), format_value(control, self.settings[control]), True)
                return False
            self.settings[control] = value
            self.bus.publish(topic(DEVICE, control), format_value(control, value), True)
        else:
            log.warning("запись в %s не поддерживается", control)
            return False
        self.save_state()
        return True

    # ----- устройство в MQTT -----
    def publish_meta(self):
        pub = self.bus.publish
        pub(f"/devices/{DEVICE}/meta/name", "Винный погреб", True)
        pub(f"/devices/{DEVICE}/meta/driver", DRIVER, True)
        pub(f"/devices/{DEVICE}/meta", json.dumps({"driver": DRIVER, "title": {"ru": "Винный погреб"}}, ensure_ascii=False), True)
        pub(topic(DEVICE, "SystemEnabled") + "/meta", json.dumps({"type": "switch", "readonly": False, "order": 1, "title": {"ru": "Включение установки"}}, ensure_ascii=False), True)
        pub(topic(DEVICE, "SystemEnabled"), format_value("SystemEnabled", self.enabled), True)
        for name, meta in SETTINGS.items():
            pub(topic(DEVICE, name) + "/meta", json.dumps({"type": "value", "readonly": False, "order": meta["order"], "units": meta["units"], "min": meta["min"], "max": meta["max"],
                                                           "precision": meta["precision"], "title": {"ru": meta["title"]}}, ensure_ascii=False), True)
            pub(topic(DEVICE, name), format_value(name, self.settings[name]), True)
        for name, (order, kind, units, precision, title) in READONLY.items():
            sensor = CELL_SENSOR.get(name)
            if sensor and not self.mapping.get(sensor):
                # Датчика нет: убрать ячейку, чтобы не висело старое показание.
                pub(topic(DEVICE, name) + "/meta", "", True)
                pub(topic(DEVICE, name), "", True)
                continue
            meta = {"type": kind, "readonly": True, "order": order, "title": {"ru": title}}
            if units:
                meta["units"] = units
            if precision:
                meta["precision"] = precision
            pub(topic(DEVICE, name) + "/meta", json.dumps(meta, ensure_ascii=False), True)

    # ----- сетевое питание по ИБП -----
    def ups_values(self):
        """(состояние батареи, вход, заряд) назначенного ИБП или None."""
        device = roles.ups_device(self.mapping, list(self.values))
        base = f"/devices/{device}/controls/"
        if device is None or base + "battery_status" not in self.values:
            return None
        return tuple(number(self.values.get(base + name)) for name in UPS_CONTROLS)

    def update_mains(self, now_ms):
        """Сеть пропала - после UPS_LOSS_DELAY_S, вернулась - после UPS_RETURN_DELAY_S без перерыва."""
        ups = self.ups_values()
        if ups is None:
            self.mains_ok, self.mains_change = None, None
            return None
        status, vin, charge = ups
        raw_ok = not (status in UPS_ON_BATTERY or (vin is not None and vin < self.params["UPS_INPUT_MIN_V"]))
        if self.mains_ok is None:
            self.mains_ok = raw_ok  # первое показание принимаем сразу
        if raw_ok == self.mains_ok:
            self.mains_change = None
        else:
            if self.mains_change is None or self.mains_change[0] != raw_ok:
                self.mains_change = (raw_ok, now_ms)
            delay = self.params["UPS_RETURN_DELAY_S" if raw_ok else "UPS_LOSS_DELAY_S"]
            if now_ms - self.mains_change[1] >= delay * 1000:
                self.mains_ok, self.mains_change = raw_ok, None
                log.warning("сетевое питание %s (вход ИБП %s В, батарея %s)", "восстановлено" if raw_ok else "пропало", vin, status)
        returning = self.mains_ok is False and self.mains_change is not None and self.mains_change[0]
        self.cells["MainsReturnSec"] = (-(-(self.params["UPS_RETURN_DELAY_S"] * 1000 - (now_ms - self.mains_change[1])) // 1000)
                                        if returning else 0)
        self.cells["UpsCharge"] = charge
        self.cells["UpsLowBattery"] = self.mains_ok is False and charge is not None and charge < self.params["UPS_LOW_BATTERY"]
        return self.mains_ok

    # ----- цикл -----
    def inputs(self):
        data = {name: self.read(name) for name in roles.SENSOR_KEYS if name not in ("crankcase_temp", "outdoor_temp")}
        for place in ("room", "intake", "supply"):
            if not self.mapping.get(place + "_dew"):
                data[place + "_dew"] = dew_point(data[place + "_temp"], data[place + "_hum"])
        leak = self.addr("leak_input")
        data["leak_input"] = to_bool(self.values.get(topic(*leak))) if leak else None
        outdoor, outdoor_lost = self.outdoor_value()
        # Без обязательных устройств - как выключенная установка: всё стоит, паузы компрессора соблюдаются.
        return Inputs(system_enabled=self.enabled and not self.unconfigured, target_temp=self.settings["TargetTemp"],
                      temp_hyst=self.settings["TempHysteresis"], target_hum=self.settings["TargetHum"],
                      hum_hyst=self.settings["HumHysteresis"], mains_ok=self.mains_ok,
                      crankcase_installed=bool(self.mapping.get("crankcase_temp")), crankcase_temp=self.read("crankcase_temp"),
                      condenser_installed=bool(self.mapping.get("condenser_temp")),
                      intake_installed=bool(self.mapping.get("intake_temp")), supply_installed=bool(self.mapping.get("supply_temp")),
                      heater_installed=bool(self.mapping.get("heater")), nozzles_installed=bool(self.mapping.get("nozzles")),
                      outdoor_temp=outdoor, outdoor_sensor_lost=outdoor_lost, **data)

    def outdoor_value(self):
        """(наружная температура, уличный датчик молчит): сначала уличный датчик, без его данных - прогноз."""
        if not self.addr("outdoor_temp"):
            return self.outdoor(), False
        value = self.read("outdoor_temp")
        if value is not None and OUTDOOR_VALID[0] <= value <= OUTDOOR_VALID[1]:
            return value, False
        return self.outdoor(), True

    def write_relay(self, name, desired):
        pair = self.addr(name)
        actual = to_bool(self.values.get(topic(*pair)))
        # Сравнение с прочитанным состоянием само возвращает реле после безопасного режима модуля.
        if actual is None:
            return  # драйвер не публикует реле, писать некуда
        if actual != desired:
            self.bus.publish(topic(*pair) + "/on", "1" if desired else "0", False)

    def write_outputs(self, out):
        # Сначала выключения: клапан не должен оставаться открытым дольше компрессора.
        order = sorted((n for n in roles.RELAY_KEYS if self.addr(n)), key=lambda n: bool(getattr(out, n)))
        for name in order:
            self.write_relay(name, bool(getattr(out, name)))
        fan = self.addr("fan_speed")
        level = number(self.values.get(topic(*fan))) if fan else None
        if level is not None and abs(level - out.fan_speed) > FAN_WRITE_TOLERANCE:
            self.bus.publish(topic(*fan) + "/on", f"{out.fan_speed:g}", False)

    def write_buzzer(self, buzzer):
        device = self.mapping.get("buzzer")
        current = to_bool(self.values.get(topic(device, "enabled"))) if device else None
        if current is None:
            return
        if buzzer.frequency is not None:
            self.bus.publish(topic(device, "frequency") + "/on", str(buzzer.frequency), False)
            self.bus.publish(topic(device, "volume") + "/on", str(buzzer.volume), False)
        if buzzer.enabled != current:
            self.bus.publish(topic(device, "enabled") + "/on", "1" if buzzer.enabled else "0", False)
        if buzzer.pulse_ms:
            self.buzzer_off_later(buzzer.pulse_ms)

    def tick(self, now_ms):
        self.update_mains(now_ms)
        result = self.ctl.step(self.inputs(), now_ms)
        self.last_tick_ms = now_ms
        self.write_outputs(result.outputs)
        self.write_buzzer(result.buzzer)
        if self.unconfigured:
            result.cells["Status"] = "НЕ НАСТРОЕНО: выберите устройства в Параметрах"
        self.cells.update(result.cells)
        for name in ("UpsCharge", "UpsLowBattery", "MainsReturnSec"):
            if self.cells.get(name) is not None:
                result.cells[name] = self.cells[name]
        for name, value in result.cells.items():
            if name in READONLY:
                self.bus.publish(topic(DEVICE, name), format_value(name, value), True)
        for level, code, message in result.events:
            log.info("%s %s: %s", level, code, message)
        view = {**self.cells, "SystemEnabled": self.enabled}
        for text in self.alarms.check(view, now_ms / 1000):
            self.notify(text)
        if time.time() - self.saved_at >= STATE_SAVE_S or result.events:
            self.save_state()
        return result


def restore_retained(ctl, outdoor):
    """После переподключения к MQTT. Брокер Wiren Board хранит retained только в памяти: если перезапустился он,
    пропали описание устройств, уставки и SystemEnabled, а сами они публикуются только при старте."""
    ctl.publish_meta()
    outdoor.republish()
    log.info("MQTT: описание устройств и уставки опубликованы заново")


def sd_notify(message):
    path = os.environ.get("NOTIFY_SOCKET")
    if not path:
        return
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.connect("\0" + path[1:] if path.startswith("@") else path)
        sock.send(message.encode())
    except OSError as exc:
        log.warning("sd_notify: %s", exc)
    finally:
        sock.close()


class SettingsReader:
    def __init__(self, path=SETTINGS_FILE):
        self.path, self.mtime, self.data = path, None, {}

    def telegram(self):
        self._load()
        return dict(self.data.get("telegram", {}))

    def params(self):
        self._load()
        return dict(self.data.get("params", {}))

    def devices(self):
        """Назначения устройств; None - раздела ещё нет (установка до меню «Устройства»)."""
        self._load()
        saved = self.data.get("devices")
        return dict(saved) if isinstance(saved, dict) else None

    def _load(self):
        try:
            mtime = os.stat(self.path).st_mtime
            if mtime != self.mtime:
                with open(self.path, encoding="utf-8") as f:
                    self.data = json.load(f)
                self.mtime = mtime
        except FileNotFoundError:
            self.data = {}
        except (OSError, ValueError) as exc:
            log.warning("настройки не прочитаны: %s", exc)


def main():
    import paho.mqtt.client as mqtt

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    values, commands = {}, queue.Queue()
    connected = threading.Event()
    reconnected = threading.Event()
    stop = threading.Event()
    prefix = f"/devices/{DEVICE}/controls/"
    writable = ["SystemEnabled", *SETTINGS]
    reader = SettingsReader()
    holder = {}  # контроллер создаётся после клиента MQTT, а подписки нужны уже при подключении

    def on_connect(client, _u, _f, reason, _p):
        if reason.is_failure:
            log.warning("MQTT: отказ подключения %s", reason)
            return
        device_topics = holder["ctl"].topics() if "ctl" in holder else set()
        holder["subscribed"] = set(device_topics)
        client.subscribe([(t, 1) for t in sorted(device_topics)] + [(prefix + n, 1) for n in writable] + [(prefix + n + "/on", 1) for n in writable])
        connected.set()
        reconnected.set()
        log.info("MQTT подключён")

    def on_disconnect(_c, _u, _f, _r, _p):
        connected.clear()
        log.warning("MQTT отключён")

    def on_message(_c, _u, msg):
        text = msg.payload.decode("utf-8", "replace")
        if msg.topic.endswith("/on") and msg.topic.startswith(prefix):
            commands.put((msg.topic[len(prefix):-3], text))
        elif text == "":
            values.pop(msg.topic, None)
        else:
            values[msg.topic] = text

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=DRIVER)
    client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message

    class Bus:
        @staticmethod
        def publish(where, payload, retain=False):
            client.publish(where, payload, qos=1 if retain else 0, retain=retain)

    notifier = Notifier(reader.telegram)
    notifier.start()

    def buzzer_off_later(ms):
        device = ctl.mapping.get("buzzer")
        if device:
            threading.Timer(ms / 1000, lambda: client.publish(topic(device, "enabled") + "/on", "0")).start()

    ctl = Controller(Bus, values, notify=notifier.send, buzzer_off_later=buzzer_off_later)
    ctl.load_state()
    ctl.apply_params(reader.params())
    ctl.apply_devices(reader.devices())
    holder["ctl"] = ctl

    def resubscribe():
        """Назначения устройств поменялись: подписаться на новые каналы, отписаться от лишних."""
        new, old = ctl.topics(), holder.get("subscribed", set())
        if new - old:
            client.subscribe([(t, 1) for t in sorted(new - old)])
        if old - new:
            client.unsubscribe(sorted(old - new))
            for gone in old - new:
                if "+" not in gone:
                    values.pop(gone, None)
        holder["subscribed"] = new

    client.connect_async(MQTT_HOST, MQTT_PORT, 30)
    client.loop_start()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    # Дать брокеру прислать сохранённые значения: без них первый цикл счёл бы датчики пропавшими.
    connected.wait(STARTUP_WAIT_S)
    deadline = time.time() + STARTUP_WAIT_S
    needed = [topic(*ctl.addr(k)) for k in (*roles.RELAY_KEYS, "room_temp", "evap_temp") if ctl.addr(k)]
    while time.time() < deadline and not stop.is_set() and not all(t in values for t in needed):
        time.sleep(0.5)
    ctl.adopt_retained()
    reconnected.clear()
    ctl.publish_meta()
    outdoor = weather.WeatherService(Bus.publish, lambda: ctl.params, lambda: reader.telegram().get("proxy"), stop)
    ctl.outdoor = outdoor.outdoor_temp
    outdoor.start()
    ctl.save_state()
    sd_notify("READY=1")
    log.info("управление начато: уставка %s, влажность %s", ctl.settings["TargetTemp"], ctl.settings["TargetHum"])

    lost_since = None
    summary_day = datetime.now().date() if datetime.now().hour >= ctl.params["SUMMARY_HOUR"] else None
    while not stop.is_set():
        started = time.time()
        ctl.apply_params(reader.params())
        if ctl.apply_devices(reader.devices()):
            resubscribe()
            ctl.publish_meta()
        while not commands.empty():
            ctl.handle_command(*commands.get())
        if connected.is_set():
            lost_since = None
            if reconnected.is_set():
                reconnected.clear()
                restore_retained(ctl, outdoor)
            ctl.tick(int(started * 1000))
            sd_notify("WATCHDOG=1")
        else:
            lost_since = lost_since or started
            sd_notify("WATCHDOG=1")
            if started - lost_since >= MQTT_LOST_EXIT_S:
                log.error("нет связи с брокером %d с, перезапуск", MQTT_LOST_EXIT_S)
                break
        now = datetime.now()
        if now.hour >= ctl.params["SUMMARY_HOUR"] and summary_day != now.date():
            summary_day = now.date()
            try:
                temp, hum = daily_averages()
                notifier.send(f"ℹ Средние за 24 часа: температура {temp:.1f}°C, влажность {hum:.0f}%".replace(".", ","))
            except (sqlite3.Error, TypeError) as exc:
                log.warning("суточная сводка не собрана: %s", exc)
        stop.wait(max(0.0, CONTROL_INTERVAL_S - (time.time() - started)))
    ctl.save_state()
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
