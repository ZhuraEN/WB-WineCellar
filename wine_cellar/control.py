"""Логика управления климатом погреба без ввода-вывода.

Перенос исходных правил wb-rules один к одному: порядок проверок и пороги те же, их смысл
описан в tests/reference/controller_reference.js. Соответствие проверяется tests/test_parity.py.
Один вызов step() равен одному циклу controlLoop (5 секунд).
"""
from dataclasses import dataclass, field
from types import SimpleNamespace
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

CONTROL_INTERVAL_S = 5

EVAP_MIN_TEMP = -0.5
COOLING_MIN_ON_SEC = 180
COOLING_MIN_OFF_SEC = 480
LEAK_BUZZER_FREQUENCY = 3500
LEAK_BUZZER_VOLUME = 100
LEAK_BUZZER_BEEP_SEC = 0.5
REFRIGERANT_FAULT_FAN_MARGIN = 2.0
REFRIGERANT_FAULT_MIN = 15.0
REFRIGERANT_FAULT_BUZZER_FREQUENCY = 1800
REFRIGERANT_FAULT_BUZZER_VOLUME = 100
REFRIGERANT_FAULT_BEEP_ON_MS = 500
CO2_EXHAUST_THRESHOLD = 1200.0
VOC_EXHAUST_THRESHOLD = 800.0
EFFECTIVE_TEMP_ROOM_WEIGHT = 0.90
NO_COOLING_EVAP_TEMP = 10.0
NO_COOLING_MIN = 10.0
ROOM_TEMP_VALID_MIN = 1.0
# Датчик обратки при сбое чтения отдаёт ровно 0 °C (5 раз за 01-04.11); в погребе обратка так не остынет.
INTAKE_TEMP_VALID_MIN = 1.0
ROOM_TEMP_VALID_MAX = 60.0
ROOM_HUM_VALID_MIN = 1.0
ROOM_HUM_VALID_MAX = 100.0
SENSOR_FAULT_SEC = 120
CRANKCASE_HEAT_ON_TEMP = 5.0
CRANKCASE_HEAT_OFF_TEMP = 15.0
CRANKCASE_MIN_COMPRESSOR_START_TEMP = CRANKCASE_HEAT_ON_TEMP
# Без датчика картера подогрев включается по улице: компрессор стоит и снаружи не теплее порога.
CRANKCASE_HEAT_OUTDOOR_TEMP = 10.0
CRANKCASE_HEAT_OUTDOOR_HYST = 2.0
# Проверка компрессора по конденсатору. Через CONDENSER_CHECK_MIN после открытия клапана конденсатор должен
# нагреться на CONDENSER_RUN_RISE (или быть горячее улицы на CONDENSER_HOT_ABOVE_OUTDOOR), через столько же после
# закрытия - остыть на CONDENSER_STOP_DROP. По истории 09-12.12: за 5 мин +12…+24 °C при пуске, -8…-12 °C после.
CONDENSER_CHECK_MIN = 5.0
CONDENSER_RUN_RISE = 6.0
CONDENSER_STOP_DROP = 5.0
CONDENSER_HOT_ABOVE_OUTDOOR = 20.0
CONDENSER_MAX_TEMP = 60.0
COMPRESSOR_STARTUP_DELAY_SEC = 30
# Реле питания наружного блока в простое: 1 - выключать вместе с остановом компрессора, 0 - держать включённым,
# охлаждение тогда пускает и останавливает клапан. Отключение при выключенной системе, протечке и без сети - всегда.
OUTDOOR_POWER_OFF_IN_IDLE = 0.0
# Защита наружного блока в мороз: ниже этой наружной температуры (по онлайн-прогнозу) компрессор не пускается.
OUTDOOR_MIN_COMPRESSOR_START_TEMP = -20.0
OUTDOOR_COLD_BLOCK_ON = 1.0  # 1 - запрет действует, 0 - выключен
HEATING_FAN_SPEED = 80.0
# Испаритель при охлаждении сушит воздух: пока работает компрессор, увлажнение включается сразу,
# как влажность опустится на COOL_HUMIDIFY_DROP ниже уставки, не дожидаясь гистерезиса.
COOL_EARLY_HUMIDIFY_ON = 0.0  # 1 - включено, 0 - выключено
COOL_HUMIDIFY_DROP = 1.0
# Поддержание влажности в простое: вентилятор прогоняет воздух через мокрый испаритель и поддон и возвращает
# в погреб выжатую охлаждением влагу - с падения на IDLE_HUM_DROP ниже уставки до уставки.
IDLE_HUM_FAN_ON = 0.0  # 1 - включено, 0 - выключено
IDLE_HUM_FAN_SPEED = 30.0
IDLE_HUM_DROP = 1.0
# Плавный подход к уставке: за последние HUM_NEAR_BAND до уставки вентилятор при увлажнении замедляется до
# HUM_NEAR_FAN_SPEED, чтобы влага, уже поднятая в воздух, не перегоняла влажность выше уставки.
HUM_NEAR_FAN_ON = 0.0  # 1 - включено, 0 - выключено
HUM_NEAR_FAN_SPEED = 50.0
HUM_NEAR_BAND = 2.0
DEHUM_MIN_SUPPLY_TEMP = 9.5
DEHUM_REHEAT_HYST = 1.0
DEHUM_PURGE_TRIGGER_MIN = 3.0
DEHUM_PURGE_DURATION_SEC = 60
DEHUM_PURGE_FAN_SPEED = 70.0
DEHUM_EVAP_MIN_TEMP = 0.0
DEHUM_DEW_MARGIN = 2.0
COOL_FAN_MIN = 70.0
COOL_SUPPLY_MIN_MARGIN = 1.8  # приток не холоднее точки росы обратки плюс столько, иначе вентилятор разгоняется
COOL_SUPPLY_BAND = 2.0  # выше этого запаса ещё на столько - вентилятор замедляется
EVAP_FAN_STEP = 3.0
EVAP_FAN_MIN = 10.0

IDLE = "ОЖИДАНИЕ"
HEAT = "ОБОГРЕВ"
COOL = "ОХЛАЖДЕНИЕ"
DEHUM = "ОСУШЕНИЕ"
HUMIDIFY = "УВЛАЖНЕНИЕ"


def _number(value) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return None if n != n else n


def _valid(value, low, high) -> Optional[float]:
    n = _number(value)
    return None if n is None or n < low or n > high else n


def _or(value, fallback) -> float:
    n = _number(value)
    return fallback if n is None else n


def _clamp(value, low, high):
    return max(low, min(high, value))


def _fixed(value: float, digits: int) -> str:
    """Как Number.toFixed: половина округляется от нуля."""
    quant = Decimal(1).scaleb(-digits)
    return str(Decimal(value).quantize(quant, rounding=ROUND_HALF_UP))


@dataclass
class Inputs:
    """Показания и настройки цикла. None означает, что значения нет."""
    system_enabled: bool = True
    target_temp: Optional[float] = None
    temp_hyst: Optional[float] = None
    target_hum: Optional[float] = None
    hum_hyst: Optional[float] = None
    room_temp: Optional[float] = None
    room_hum: Optional[float] = None
    room_dew: Optional[float] = None
    room_co2: Optional[float] = None
    room_voc: Optional[float] = None
    room_sound: Optional[float] = None
    room_illuminance: Optional[float] = None
    room_motion: Optional[float] = None
    intake_temp: Optional[float] = None
    intake_hum: Optional[float] = None
    intake_dew: Optional[float] = None
    supply_temp: Optional[float] = None
    supply_hum: Optional[float] = None
    supply_dew: Optional[float] = None
    evap_temp: Optional[float] = None
    crankcase_temp: Optional[float] = None
    # Датчика картера может не быть. По умолчанию он есть - так работали правила (эталон и теневой режим),
    # хотя их «картер» на деле был конденсатором.
    crankcase_installed: bool = True
    condenser_temp: Optional[float] = None
    condenser_installed: bool = False
    # Необязательные устройства (меню «Устройства»). По умолчанию есть - так работали правила (эталон).
    intake_installed: bool = True  # без датчика обратки вместо неё - воздух погреба
    supply_installed: bool = True  # без датчика притока нет догрева при осушении и подстройки вентилятора по притоку
    heater_installed: bool = True  # без нагревателя обогрева нет
    nozzles_installed: bool = True  # без форсунок увлажнения нет
    leak_input: Optional[bool] = None
    mains_ok: Optional[bool] = None  # сетевое питание по ИБП; None - ИБП нет или он молчит
    outdoor_temp: Optional[float] = None  # уличный датчик, без него онлайн-прогноз; None - данных нет, ограничение не действует
    outdoor_sensor_lost: bool = False  # уличный датчик установлен, но молчит


@dataclass
class Outputs:
    compressor: bool = False
    heater: bool = False
    exhaust: bool = False
    crankcase: bool = False
    nozzles: bool = False
    valve: bool = False
    fan_relay: bool = False
    fan_speed: float = 0.0


@dataclass
class Buzzer:
    enabled: bool = False
    frequency: Optional[int] = None
    volume: Optional[int] = None
    pulse_ms: int = 0  # сколько держать звук, затем выключить


@dataclass
class Result:
    outputs: Outputs
    buzzer: Buzzer
    cells: dict = field(default_factory=dict)  # значения ячеек; нет ключа - ячейку не трогать
    events: list = field(default_factory=list)  # (уровень, код, сообщение)


# Параметры, которые можно поменять без правки кода (страница «Параметры»). Значения по умолчанию - константы выше.
TUNABLE = ("COOL_EARLY_HUMIDIFY_ON", "IDLE_HUM_FAN_ON", "IDLE_HUM_FAN_SPEED", "HUM_NEAR_FAN_ON", "HUM_NEAR_FAN_SPEED", "OUTDOOR_COLD_BLOCK_ON", "OUTDOOR_MIN_COMPRESSOR_START_TEMP", "COOLING_MIN_ON_SEC", "COOLING_MIN_OFF_SEC", "COMPRESSOR_STARTUP_DELAY_SEC", "OUTDOOR_POWER_OFF_IN_IDLE", "EFFECTIVE_TEMP_ROOM_WEIGHT", "COOL_FAN_MIN", "COOL_SUPPLY_MIN_MARGIN", "COOL_SUPPLY_BAND", "EVAP_FAN_STEP", "EVAP_FAN_MIN", "HEATING_FAN_SPEED", "DEHUM_EVAP_MIN_TEMP", "DEHUM_DEW_MARGIN", "DEHUM_MIN_SUPPLY_TEMP", "DEHUM_REHEAT_HYST", "DEHUM_PURGE_TRIGGER_MIN", "DEHUM_PURGE_DURATION_SEC", "DEHUM_PURGE_FAN_SPEED", "EVAP_MIN_TEMP", "CRANKCASE_HEAT_ON_TEMP", "CRANKCASE_HEAT_OFF_TEMP", "CRANKCASE_MIN_COMPRESSOR_START_TEMP", "CRANKCASE_HEAT_OUTDOOR_TEMP", "CONDENSER_CHECK_MIN", "CONDENSER_RUN_RISE", "CONDENSER_STOP_DROP", "CONDENSER_MAX_TEMP", "SENSOR_FAULT_SEC", "NO_COOLING_EVAP_TEMP", "NO_COOLING_MIN", "REFRIGERANT_FAULT_MIN", "REFRIGERANT_FAULT_FAN_MARGIN", "CO2_EXHAUST_THRESHOLD", "VOC_EXHAUST_THRESHOLD")


class CellarController:
    def __init__(self, params=None):
        self.set_params(params)
        self.temp_demand = IDLE
        self.thermal_mode = IDLE
        self.humidity_mode = IDLE
        self.compressor_state = False
        self.compressor_change_ms = 0
        self.valve_state = False
        self.fan_was_on = False
        self.humidify_state = False
        self.humidify_early = False  # увлажнение включено ранним правилом, а не гистерезисом
        self.idle_hum_fan = False
        self.evap_fan_speed = 60.0
        self.exhaust_humidity_latch = False
        self.dehum_reheat_latch = False
        self.evap_below_dew_since_ms = 0
        self.purge_active = False
        self.purge_start_ms = 0
        self.crankcase_state = False
        self.buzzer_beep_on = False
        self.buzzer_phase_change_ms = 0
        self.refrigerant_stuck_since_ms = 0
        self.no_cooling_since_ms = 0
        self.sensor_lost_since_ms = 0
        self._reset_condenser_check()

    def _reset_condenser_check(self):
        self.cond_open_ms = 0  # когда открылся клапан; 0 - закрыт
        self.cond_at_open = None
        self.cond_close_ms = 0  # когда закрылся клапан; 0 - останов не проверяем
        self.cond_at_close = None
        self.no_stop_fault = False  # держится до следующего пуска

    def set_params(self, values=None):
        """Подменяет константы. Ключи вне TUNABLE не принимаются."""
        values = values or {}
        self.p = SimpleNamespace(**{name: values.get(name, globals()[name]) for name in TUNABLE})

    def step(self, i: Inputs, now: int) -> Result:
        p = self.p
        out = Outputs()
        buzzer = Buzzer()
        cells = {}
        events = []
        # Значение параметра со страницы - для показа в устройстве Wiren Board, только чтение.
        cells["OutdoorPowerOffInIdle"] = bool(p.OUTDOOR_POWER_OFF_IN_IDLE)

        # Подогрев картера и вытяжка по CO2/VOC работают независимо от SystemEnabled.
        crankcase_raw = _valid(i.crankcase_temp, -40, 150) if i.crankcase_installed else None
        crankcase_valid = crankcase_raw is not None
        crankcase_temp = crankcase_raw if crankcase_valid else 0
        if not i.crankcase_installed:
            # Без датчика картера - по улице: при работе компрессора картер греется сам; без данных об улице
            # греем, пока компрессор стоит, - лишний подогрев дешевле масла в цилиндрах.
            outdoor_now = _number(i.outdoor_temp)
            if self.compressor_state:
                self.crankcase_state = False
            elif outdoor_now is None:
                self.crankcase_state = True
            elif self.crankcase_state:
                self.crankcase_state = outdoor_now < p.CRANKCASE_HEAT_OUTDOOR_TEMP + CRANKCASE_HEAT_OUTDOOR_HYST
            else:
                self.crankcase_state = outdoor_now <= p.CRANKCASE_HEAT_OUTDOOR_TEMP
        elif not crankcase_valid:
            pass
        elif self.crankcase_state and crankcase_temp >= p.CRANKCASE_HEAT_OFF_TEMP:
            self.crankcase_state = False
        elif not self.crankcase_state and crankcase_temp <= p.CRANKCASE_HEAT_ON_TEMP:
            self.crankcase_state = True
        out.crankcase = self.crankcase_state
        if crankcase_valid:
            cells["CrankcaseTemp"] = crankcase_temp
        condenser_valid = i.condenser_installed and _valid(i.condenser_temp, -40, 150) is not None
        if condenser_valid:
            cells["CondenserTemp"] = _number(i.condenser_temp)

        room_co2 = _or(i.room_co2, 0)
        room_voc = _or(i.room_voc, 0)
        air_quality_bad = room_co2 > p.CO2_EXHAUST_THRESHOLD or room_voc > p.VOC_EXHAUST_THRESHOLD
        out.exhaust = air_quality_bad
        if _valid(i.room_co2, 0, 100000) is not None:
            cells["RoomCO2"] = room_co2
        if _valid(i.room_voc, 0, 100000) is not None:
            cells["RoomVOC"] = room_voc

        leak_detected = i.leak_input is not None and not i.leak_input
        cells["LeakDetected"] = leak_detected
        # Без сети нагрузки на 230 В всё равно стоят. Реле выключаем, чтобы после возвращения питания
        # всё не включилось разом, а компрессор выдержал паузу простоя.
        mains_lost = i.mains_ok is False
        cells["MainsLost"] = mains_lost

        if leak_detected:
            if now - self.buzzer_phase_change_ms >= LEAK_BUZZER_BEEP_SEC * 1000:
                self.buzzer_beep_on = not self.buzzer_beep_on
                self.buzzer_phase_change_ms = now
            buzzer.frequency = LEAK_BUZZER_FREQUENCY
            buzzer.volume = LEAK_BUZZER_VOLUME
            buzzer.enabled = self.buzzer_beep_on
        else:
            self.buzzer_beep_on = False
            self.buzzer_phase_change_ms = 0

        if not i.system_enabled or leak_detected or mains_lost:
            if mains_lost:
                out.exhaust = False
                out.crankcase = False
            cells.update({
                "Status": "ПРОТЕЧКА - система отключена" if leak_detected else ("НЕТ СЕТЕВОГО ПИТАНИЯ - система остановлена" if mains_lost else "Система отключена"),
                "CoolingActive": False, "HeatingActive": False, "Humidifying": False,
                "Dehumidifying": False, "IdleActive": False, "PurgeActive": False,
                "FreezeProtect": False, "RefrigerantFault": False, "NoCoolingFault": False,
                "SensorFault": False, "OutdoorColdBlock": False, "StartupLeftSec": 0, "CompressorHoldSec": 0,
                "CompressorWaitSec": 0, "PurgeLeftSec": 0, "Fan010": 0, "EarlyHumidifying": False, "IdleHumFan": False,
                "CompressorNoStartFault": False, "CompressorNoStopFault": False, "CondenserOverheat": False,
            })
            self._reset_condenser_check()  # питание ККБ снято, проверять нечего
            self.fan_was_on = False
            self.idle_hum_fan = False
            self.exhaust_humidity_latch = False
            self.dehum_reheat_latch = False
            self.purge_active = False
            self.evap_below_dew_since_ms = 0
            self.refrigerant_stuck_since_ms = 0
            self.no_cooling_since_ms = 0
            self.sensor_lost_since_ms = 0
            # Пауза простоя считается от настоящего останова; если ККБ уже стоял, простой не обнуляем.
            if self.compressor_state:
                self.compressor_change_ms = now
            self.temp_demand = IDLE
            self.humidity_mode = IDLE
            self.humidify_early = False
            self.thermal_mode = IDLE
            self.compressor_state = False
            self.valve_state = False
            self._mirror_relays(out, cells)
            return Result(out, buzzer, cells, events)

        room_valid = (_valid(i.room_temp, ROOM_TEMP_VALID_MIN, ROOM_TEMP_VALID_MAX) is not None
                      and _valid(i.room_hum, ROOM_HUM_VALID_MIN, ROOM_HUM_VALID_MAX) is not None)
        supply_valid = i.supply_installed and _valid(i.supply_temp, -40, 80) is not None
        evap_valid = _valid(i.evap_temp, -40, 80) is not None

        room_temp = _or(i.room_temp, 0)
        room_hum = _or(i.room_hum, 0)
        if i.intake_installed:
            intake_valid = (_valid(i.intake_temp, INTAKE_TEMP_VALID_MIN, 80) is not None
                            and _valid(i.intake_dew, -60, 80) is not None)
            intake_temp = _or(i.intake_temp, 0)
            intake_dew = _or(i.intake_dew, 0)
        else:
            # Без датчика обратки на испаритель идёт воздух погреба: его температура и точка росы.
            intake_valid = room_valid and _valid(i.room_dew, -60, 80) is not None
            intake_temp, intake_dew = room_temp, _or(i.room_dew, 0)
        evap_temp = _or(i.evap_temp, 0)
        supply_temp = _or(i.supply_temp, 0)

        if room_valid:
            cells.update({
                "RoomTemp": room_temp, "RoomHum": room_hum, "RoomDewPoint": _or(i.room_dew, 0),
                "RoomSound": _or(i.room_sound, 0), "RoomIlluminance": _or(i.room_illuminance, 0),
                "RoomMotion": _or(i.room_motion, 0),
            })
        if intake_valid and i.intake_installed:
            cells.update({"IntakeTemp": intake_temp, "IntakeHum": _or(i.intake_hum, 0), "IntakeDewPoint": intake_dew})
        if evap_valid:
            cells["EvapTemp"] = evap_temp
        if supply_valid:
            cells.update({"SupplyTemp": supply_temp, "SupplyHum": _or(i.supply_hum, 0), "SupplyDewPoint": _or(i.supply_dew, 0)})

        # Необязательные датчики считаются, только если установлены.
        sensors_lost = (not (room_valid and intake_valid and evap_valid)
                        or (i.supply_installed and not supply_valid)
                        or (i.crankcase_installed and not crankcase_valid)
                        or (i.condenser_installed and not condenser_valid) or i.outdoor_sensor_lost)
        if not sensors_lost:
            self.sensor_lost_since_ms = 0
        elif not self.sensor_lost_since_ms:
            self.sensor_lost_since_ms = now
        sensor_fault = bool(self.sensor_lost_since_ms) and now - self.sensor_lost_since_ms >= p.SENSOR_FAULT_SEC * 1000
        cells["SensorFault"] = sensor_fault

        target_temp = _or(i.target_temp, 12.5)
        temp_hyst = _clamp(_or(i.temp_hyst, 0.5), 0.1, 3.0)
        target_hum = _or(i.target_hum, 70)
        hum_hyst = _clamp(_or(i.hum_hyst, 3.0), 1.0, 15.0)

        effective_room_temp = (
            p.EFFECTIVE_TEMP_ROOM_WEIGHT * room_temp + (1 - p.EFFECTIVE_TEMP_ROOM_WEIGHT) * intake_temp
            if self.fan_was_on and intake_valid else room_temp)

        if self.temp_demand == HEAT:
            if effective_room_temp >= target_temp:
                self.temp_demand = IDLE
        elif self.temp_demand == COOL:
            if effective_room_temp <= target_temp:
                self.temp_demand = IDLE
        elif effective_room_temp < target_temp - temp_hyst:
            self.temp_demand = HEAT
        elif effective_room_temp > target_temp + temp_hyst:
            self.temp_demand = COOL

        if self.humidity_mode == DEHUM:
            if room_hum <= target_hum:
                self.humidity_mode = IDLE
        elif self.humidity_mode == HUMIDIFY:
            if room_hum >= target_hum:
                self.humidity_mode = IDLE
            elif room_hum < target_hum - hum_hyst:
                self.humidify_early = False  # ниже гистерезиса увлажнение включилось бы и так: дальше оно обычное
        elif room_hum > target_hum + hum_hyst:
            self.humidity_mode = DEHUM
        elif room_hum < target_hum - hum_hyst:
            self.humidity_mode = HUMIDIFY
            self.humidify_early = False
        elif (p.COOL_EARLY_HUMIDIFY_ON and self.compressor_state and self.thermal_mode == COOL
              and room_hum <= target_hum - COOL_HUMIDIFY_DROP):
            self.humidity_mode = HUMIDIFY
            self.humidify_early = True

        # Чего нет, того не включаем: без нагревателя не греем, без форсунок не увлажняем.
        if not i.heater_installed and self.temp_demand == HEAT:
            self.temp_demand = IDLE
        if not i.nozzles_installed and self.humidity_mode == HUMIDIFY:
            self.humidity_mode = IDLE
            self.humidify_early = False

        # Без данных о погребе нет оснований ни греть, ни охлаждать, ни менять влажность.
        if not room_valid:
            self.temp_demand = IDLE
            self.humidity_mode = IDLE

        if self.temp_demand == HEAT:
            self.thermal_mode = HEAT
        elif self.humidity_mode == DEHUM:
            self.thermal_mode = DEHUM
        elif self.temp_demand == COOL:
            self.thermal_mode = COOL
        else:
            self.thermal_mode = IDLE

        compressor_desired = evap_valid and self.thermal_mode in (COOL, DEHUM)
        # Пуск запрещаем только новый: уже работающий компрессор доработает цикл.
        outdoor = _number(i.outdoor_temp)
        too_cold_outside = (bool(p.OUTDOOR_COLD_BLOCK_ON) and compressor_desired and not self.compressor_state
                            and outdoor is not None and outdoor < p.OUTDOOR_MIN_COMPRESSOR_START_TEMP)
        if too_cold_outside:
            compressor_desired = False
        cells["OutdoorColdBlock"] = too_cold_outside
        waiting_for_crankcase = False
        # Прогрев картера ждём только по настоящему датчику картера: без его данных пуск не запрещаем.
        if (compressor_desired and not self.compressor_state and crankcase_valid
                and crankcase_temp < p.CRANKCASE_MIN_COMPRESSOR_START_TEMP):
            compressor_desired = False
            waiting_for_crankcase = True
        # Остаток пауз для таймеров на странице: минимальная работа (уже не нужен, но держим) и пауза перед пуском.
        hold_left = wait_left = 0
        if compressor_desired != self.compressor_state:
            hold = p.COOLING_MIN_ON_SEC if self.compressor_state else p.COOLING_MIN_OFF_SEC
            remaining = hold * 1000 - (now - self.compressor_change_ms)
            if remaining > 0:
                if self.compressor_state:
                    hold_left = -(-remaining // 1000)
                else:
                    wait_left = -(-remaining // 1000)
            if now - self.compressor_change_ms >= hold * 1000:
                self.compressor_state = compressor_desired
                self.compressor_change_ms = now
                if self.compressor_state:
                    events.append(("INFO", "COMPRESSOR", f"Пуск ККБ, клапан откроется через {p.COMPRESSOR_STARTUP_DELAY_SEC} сек"))

        cells["CompressorHoldSec"], cells["CompressorWaitSec"] = hold_left, wait_left
        freeze_protect = evap_valid and evap_temp <= p.EVAP_MIN_TEMP
        if not evap_valid and self.compressor_state:
            self.compressor_state = False
            self.compressor_change_ms = now
            events.append(("WARN", "SENSOR", "Нет данных датчика испарителя, охлаждение остановлено"))
        if freeze_protect and self.compressor_state:
            self.compressor_state = False
            self.compressor_change_ms = now
            events.append(("WARN", "FREEZE", f"Защита испарителя: {_fixed(evap_temp, 2)}°C, охлаждение остановлено"))

        startup_pending = self.compressor_state and now - self.compressor_change_ms < p.COMPRESSOR_STARTUP_DELAY_SEC * 1000
        # Сколько секунд осталось до открытия клапана после пуска - для обратного отсчёта на странице.
        cells["StartupLeftSec"] = -(-(p.COMPRESSOR_STARTUP_DELAY_SEC * 1000 - (now - self.compressor_change_ms)) // 1000) if startup_pending else 0
        self.valve_state = self.compressor_state and not startup_pending
        no_start_fault, condenser_overheat = self._check_condenser(i, now, events,
                                                                    _number(i.condenser_temp) if condenser_valid else None)

        heating_on = self.thermal_mode == HEAT

        if self.thermal_mode == DEHUM and supply_valid and i.heater_installed:
            if self.dehum_reheat_latch:
                self.dehum_reheat_latch = supply_temp < p.DEHUM_MIN_SUPPLY_TEMP + p.DEHUM_REHEAT_HYST
            else:
                self.dehum_reheat_latch = supply_temp < p.DEHUM_MIN_SUPPLY_TEMP
        else:
            self.dehum_reheat_latch = False

        dehum_active = self.thermal_mode == DEHUM and self.valve_state
        cooling_only_active = self.thermal_mode == COOL and self.valve_state

        if dehum_active:
            if evap_temp < intake_dew:
                if not self.evap_below_dew_since_ms:
                    self.evap_below_dew_since_ms = now
            else:
                self.evap_below_dew_since_ms = 0
            if self.purge_active:
                if now - self.purge_start_ms >= p.DEHUM_PURGE_DURATION_SEC * 1000:
                    self.purge_active = False
                    self.evap_below_dew_since_ms = now
                    events.append(("INFO", "PURGE", "Продувка испарителя завершена"))
            elif self.evap_below_dew_since_ms and now - self.evap_below_dew_since_ms >= p.DEHUM_PURGE_TRIGGER_MIN * 60000:
                self.purge_active = True
                self.purge_start_ms = now
                events.append(("INFO", "PURGE", "Испаритель непрерывно ниже точки росы, продувка"))
        else:
            self.purge_active = False
            self.evap_below_dew_since_ms = 0
        cells["PurgeLeftSec"] = -(-(p.DEHUM_PURGE_DURATION_SEC * 1000 - (now - self.purge_start_ms)) // 1000) if self.purge_active else 0

        if not intake_valid:
            pass  # без точки росы обратки скорость вентилятора не меняем
        elif dehum_active and not self.purge_active:
            upper = max(p.DEHUM_EVAP_MIN_TEMP, intake_dew - p.DEHUM_DEW_MARGIN)
            if evap_temp < p.DEHUM_EVAP_MIN_TEMP:
                self.evap_fan_speed = _clamp(self.evap_fan_speed + p.EVAP_FAN_STEP, p.EVAP_FAN_MIN, 100)
            elif evap_temp > upper:
                self.evap_fan_speed = _clamp(self.evap_fan_speed - p.EVAP_FAN_STEP, p.EVAP_FAN_MIN, 100)
        elif cooling_only_active and supply_valid:
            if supply_temp < intake_dew + p.COOL_SUPPLY_MIN_MARGIN:
                self.evap_fan_speed = _clamp(self.evap_fan_speed + p.EVAP_FAN_STEP, p.COOL_FAN_MIN, 100)
            elif supply_temp > intake_dew + p.COOL_SUPPLY_MIN_MARGIN + p.COOL_SUPPLY_BAND:
                self.evap_fan_speed = _clamp(self.evap_fan_speed - p.EVAP_FAN_STEP, p.COOL_FAN_MIN, 100)

        refrigerant_condition = (dehum_active and intake_valid
                                 and self.evap_fan_speed <= p.EVAP_FAN_MIN + p.REFRIGERANT_FAULT_FAN_MARGIN
                                 and evap_temp > max(p.DEHUM_EVAP_MIN_TEMP, intake_dew - p.DEHUM_DEW_MARGIN))
        if refrigerant_condition:
            if not self.refrigerant_stuck_since_ms:
                self.refrigerant_stuck_since_ms = now
        else:
            self.refrigerant_stuck_since_ms = 0
        refrigerant_fault = bool(self.refrigerant_stuck_since_ms) and now - self.refrigerant_stuck_since_ms >= p.REFRIGERANT_FAULT_MIN * 60000
        cells["RefrigerantFault"] = refrigerant_fault

        if self.valve_state and evap_valid and evap_temp >= p.NO_COOLING_EVAP_TEMP:
            if not self.no_cooling_since_ms:
                self.no_cooling_since_ms = now
        else:
            self.no_cooling_since_ms = 0
        no_cooling_fault = bool(self.no_cooling_since_ms) and now - self.no_cooling_since_ms >= p.NO_COOLING_MIN * 60000
        cells["NoCoolingFault"] = no_cooling_fault

        if refrigerant_fault and not leak_detected:
            buzzer.frequency = REFRIGERANT_FAULT_BUZZER_FREQUENCY
            buzzer.volume = REFRIGERANT_FAULT_BUZZER_VOLUME
            buzzer.enabled = True
            buzzer.pulse_ms = REFRIGERANT_FAULT_BEEP_ON_MS

        # Увлажнение: вода в поддон холодного испарителя не испаряется, а намерзает.
        self.humidify_state = self.humidity_mode == HUMIDIFY and evap_temp > 0

        # Испаритель холоднее точки росы влагу собирал бы, а не отдавал - тогда вентилятор в простое не нужен.
        idle_hum_possible = (bool(p.IDLE_HUM_FAN_ON) and room_valid and self.thermal_mode == IDLE and not self.compressor_state
                             and not self.humidify_state and i.room_dew is not None and evap_temp > i.room_dew)
        if not idle_hum_possible:
            self.idle_hum_fan = False
        elif self.idle_hum_fan:
            self.idle_hum_fan = room_hum < target_hum
        else:
            self.idle_hum_fan = room_hum <= target_hum - IDLE_HUM_DROP

        fan_on = self.compressor_state or heating_on or self.humidify_state or self.idle_hum_fan
        compressor_for_evap = self.compressor_state and self.thermal_mode in (DEHUM, COOL)
        if self.compressor_state and self.thermal_mode == COOL:
            self.evap_fan_speed = max(self.evap_fan_speed, p.COOL_FAN_MIN)
        if self.purge_active:
            fan_speed = p.DEHUM_PURGE_FAN_SPEED
        elif compressor_for_evap:
            fan_speed = self.evap_fan_speed
        elif self.humidify_state:
            fan_speed = 100
            if p.HUM_NEAR_FAN_ON:
                left = _clamp((target_hum - room_hum) / HUM_NEAR_BAND, 0, 1)
                fan_speed = p.HUM_NEAR_FAN_SPEED + (100 - p.HUM_NEAR_FAN_SPEED) * left
        elif heating_on:
            fan_speed = p.HEATING_FAN_SPEED
        elif self.idle_hum_fan:
            fan_speed = p.IDLE_HUM_FAN_SPEED
        else:
            fan_speed = 0

        if self.exhaust_humidity_latch:
            self.exhaust_humidity_latch = room_hum > target_hum
        else:
            self.exhaust_humidity_latch = room_hum > target_hum + hum_hyst
        if air_quality_bad or refrigerant_fault:
            exhaust_desired = True
        elif self.purge_active or self.thermal_mode == DEHUM or self.humidify_state:
            exhaust_desired = False
        elif self.thermal_mode in (COOL, HEAT):
            exhaust_desired = self.exhaust_humidity_latch
        else:
            exhaust_desired = False

        self.fan_was_on = fan_on

        out.nozzles = self.humidify_state and fan_on
        out.valve = self.valve_state
        out.fan_relay = fan_on
        # Компрессор не остановился после закрытия клапана - работает без расхода: питание снимаем до следующего пуска.
        out.compressor = self.compressor_state or (not p.OUTDOOR_POWER_OFF_IN_IDLE and not self.no_stop_fault)
        out.heater = heating_on or self.dehum_reheat_latch
        out.exhaust = exhaust_desired
        out.fan_speed = _clamp(fan_speed, 0, 100)

        display = self.thermal_mode
        if too_cold_outside:
            display = "ХОЛОДНО СНАРУЖИ"
        elif waiting_for_crankcase:
            display = "ПРОГРЕВ КАРТЕРА"
        elif startup_pending:
            display = "ЗАПУСК ККБ"

        status = (f"{_fixed(effective_room_temp, 2)}°C | {_fixed(room_hum, 0)}% | " if room_valid else "НЕТ ДАННЫХ ПОГРЕБА | ") + display
        if self.humidify_state:
            status += " | УВЛАЖНЕНИЕ"
        if self.idle_hum_fan:
            status += " | ПОДДЕРЖАНИЕ ВЛАЖНОСТИ"
        if self.purge_active:
            status += " | ПРОДУВКА"
        if freeze_protect:
            status += " | ЗАЩИТА ОТ ЗАМОРОЗКИ"
        if refrigerant_fault:
            status += " | АВАРИЯ ХОЛОДА"
        if no_cooling_fault:
            status += " | НЕТ ХОЛОДА"
        if sensor_fault:
            status += " | НЕТ ДАННЫХ ДАТЧИКОВ"
        if no_start_fault:
            status += " | КОМПРЕССОР НЕ ЗАПУСТИЛСЯ"
        if self.no_stop_fault:
            status += " | КОМПРЕССОР НЕ ОСТАНОВИЛСЯ"
        if condenser_overheat:
            status += " | ПЕРЕГРЕВ КОНДЕНСАТОРА"

        cells.update({
            "CoolingActive": self.thermal_mode == COOL,
            "HeatingActive": heating_on,
            "Humidifying": self.humidify_state,
            "EarlyHumidifying": self.humidify_state and self.humidify_early and self.compressor_state,
            "IdleHumFan": self.idle_hum_fan,
            "Dehumidifying": self.thermal_mode == DEHUM,
            "IdleActive": self.thermal_mode == IDLE,
            "PurgeActive": self.purge_active,
            "FreezeProtect": freeze_protect,
            "CompressorNoStartFault": no_start_fault,
            "CompressorNoStopFault": self.no_stop_fault,
            "CondenserOverheat": condenser_overheat,
            "Fan010": fan_speed,
            "Status": status,
        })
        self._mirror_relays(out, cells)
        # Ячейка - работа компрессора, а не питание: по ней плитка, графики, пуски и доля работы.
        cells["OutdoorUnit"] = self.compressor_state
        return Result(out, buzzer, cells, events)

    def _check_condenser(self, i: Inputs, now: int, events: list, cond: Optional[float]):
        """Работает ли компрессор на самом деле: при открытом клапане конденсатор греется, после закрытия остывает.
        Возвращает (не запустился, перегрев); «не остановился» держится в self.no_stop_fault до следующего пуска."""
        p = self.p
        check_ms = p.CONDENSER_CHECK_MIN * 60000
        if self.valve_state:
            if not self.cond_open_ms:
                self.cond_open_ms, self.cond_at_open = now, cond
                self.cond_close_ms, self.cond_at_close = 0, None
            elif self.cond_at_open is None:
                self.cond_at_open = cond  # датчик появился позже открытия
        elif self.cond_open_ms:
            self.cond_open_ms, self.cond_at_open = 0, None
            self.cond_close_ms, self.cond_at_close = now, cond
        if self.compressor_state:
            self.no_stop_fault = False  # новый пуск: питание снова нужно
            if not self.valve_state:
                self.cond_close_ms = 0  # пуск раньше проверки останова - проверять нечего

        no_start = False
        if self.valve_state and cond is not None and self.cond_at_open is not None and now - self.cond_open_ms >= check_ms:
            outdoor = _number(i.outdoor_temp)
            hot = outdoor is not None and cond >= outdoor + CONDENSER_HOT_ABOVE_OUTDOOR
            no_start = cond - self.cond_at_open < p.CONDENSER_RUN_RISE and not hot

        # Останов проверяется один раз: позже конденсатор может нагреть солнце.
        if self.cond_close_ms and now - self.cond_close_ms >= check_ms:
            if cond is not None and self.cond_at_close is not None and self.cond_at_close - cond < p.CONDENSER_STOP_DROP:
                self.no_stop_fault = True
                events.append(("WARN", "CONDENSER", f"Клапан закрыт {_fixed(p.CONDENSER_CHECK_MIN, 0)} мин, а конденсатор не остывает:"
                                                    f" {_fixed(self.cond_at_close, 1)} → {_fixed(cond, 1)}°C. Питание ККБ снято"))
            self.cond_close_ms = 0
        return no_start, cond is not None and cond >= p.CONDENSER_MAX_TEMP

    @staticmethod
    def _mirror_relays(out: Outputs, cells: dict) -> None:
        cells.update({
            "Crankcase": out.crankcase, "OutdoorUnit": out.compressor, "ValveRelay": out.valve,
            "HeaterRelay": out.heater, "NozzlesRelay": out.nozzles, "FanRelay": out.fan_relay,
            "ExhaustRelay": out.exhaust,
        })
