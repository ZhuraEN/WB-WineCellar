"""Сервис управления: те же команды реле, что у эталона, блокировка, тревоги, настройки, восстановление."""
import gzip
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from wine_cellar import devices as roles  # noqa: E402
from tests.example import MAPPING as EXAMPLE  # noqa: E402
from wine_cellar import service as sv  # noqa: E402

T0 = 1_800_000_000_000


def at(role, mapping=None):
    """Топик канала роли при назначениях по умолчанию (или указанных)."""
    return sv.topic(*roles.split((mapping or EXAMPLE)[role]))


SENSORS = [k for k in roles.SENSOR_KEYS if EXAMPLE[k]]


class FakeBus:
    def __init__(self, values):
        self.values, self.sent = values, []

    def publish(self, where, payload, retain=False):
        self.sent.append((where, payload, retain))
        if retain:
            self.values[where] = payload


def records():
    with gzip.open(ROOT / "tests" / "trace_scenario.jsonl.gz", "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def base_values():
    v = {}
    for name in SENSORS:
        v[at(name)] = "12"
    v[at("leak_input")] = "1"
    v[at("room_hum")] = "70"
    v[at("condenser_temp")] = "13"
    for name in roles.RELAY_KEYS:
        v[at(name)] = "0"
    v[at("fan_speed")] = "0"
    v[sv.topic("buzzer", "enabled")] = "0"
    return v


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.state = os.path.join(self.dir.name, "state.json")
        self.values = base_values()
        self.bus = FakeBus(self.values)
        self.notes = []

    def tearDown(self):
        self.dir.cleanup()

    def controller(self):
        c = sv.Controller(self.bus, self.values, state_path=self.state, notify=self.notes.append)
        c.apply_devices(EXAMPLE)
        c.load_state()
        c.settings = c.settings or {"TargetTemp": 12.0, "TempHysteresis": 0.5, "TargetHum": 70.0, "HumHysteresis": 2.0}
        return c

    def relay_writes(self):
        return [(w, p) for w, p, r in self.bus.sent if w.endswith("/on")]

    def apply_writes(self):
        """Драйвер выполнил команды: реле приняли записанные значения."""
        for where, payload, _r in self.bus.sent:
            if where.endswith("/on"):
                self.values[where[:-3]] = payload
        self.bus.sent.clear()


class ParityWithReference(Base):
    def test_relays_follow_reference_trace(self):
        """Сервис на реальных топиках приводит реле к тем же состояниям, что эталонный контроллер."""
        c = self.controller()
        c.apply_params({"OUTDOOR_POWER_OFF_IN_IDLE": 1})  # эталон - правила, они питание ККБ в простое отключали
        # Правила считали датчик конденсатора датчиком картера: в эталоне он установлен как картер.
        legacy = roles.split(EXAMPLE["condenser_temp"])
        c.apply_devices({**EXAMPLE, "crankcase_temp": EXAMPLE["condenser_temp"]})
        names = {"compressor": "compressor", "heater": "heater", "exhaust": "exhaust", "crankcase": "crankcase", "nozzles": "nozzles", "valve": "valve", "fan_relay": "fan_relay"}
        checked = 0
        for rec in records():
            s = rec["s"]
            c.enabled = s["enabled"]
            c.settings = {"TargetTemp": s["targetTemp"], "TempHysteresis": s["tempHyst"], "TargetHum": s["targetHum"], "HumHysteresis": s["humHyst"]}
            for name in SENSORS:
                value = rec["i"].get(name)
                if value is None:
                    self.values.pop(at(name), None)
                else:
                    self.values[at(name)] = str(value)
            if rec["i"].get("crankcase_temp") is None:
                self.values.pop(sv.topic(*legacy), None)
            else:
                self.values[sv.topic(*legacy)] = str(rec["i"]["crankcase_temp"])
            leak = rec["i"].get("leak_input")
            if leak is None:
                self.values.pop(at("leak_input"), None)
            else:
                self.values[at("leak_input")] = "1" if leak else "0"
            c.tick(rec["t"])
            self.apply_writes()
            for name in names:
                self.assertEqual(self.values[at(name)], "1" if rec["o"][name] else "0", (rec["t"], name))
            self.assertAlmostEqual(float(self.values[at("fan_speed")]), rec["o"]["fan_speed"], delta=sv.FAN_WRITE_TOLERANCE)
            checked += 1
        self.assertGreater(checked, 2000)


class Writes(Base):
    def test_no_write_when_relay_already_right(self):
        c = self.controller()
        c.apply_params({"OUTDOOR_POWER_OFF_IN_IDLE": 1})  # в base_values все реле выключены
        c.outdoor = lambda: 20.0  # тепло: подогрев картера по улице не нужен
        c.tick(T0)
        self.assertEqual(self.relay_writes(), [])

    def test_relay_restored_after_module_safety_mode(self):
        c = self.controller()
        self.values[at("room_temp")] = "13"
        now = T0
        for _ in range(10):
            now += 5000
            c.tick(now)
            self.apply_writes()
        self.assertEqual(self.values[at("compressor")], "1")
        self.values[at("compressor")] = "0"  # модуль сам выключил выход
        c.tick(now + 5000)
        self.assertIn((at("compressor") + "/on", "1"), self.relay_writes())

    def test_missing_relay_is_not_written(self):
        c = self.controller()
        del self.values[at("crankcase")]
        self.values[at("condenser_temp")] = "2"
        c.tick(T0)
        self.assertEqual([w for w in self.relay_writes() if "K1" in w[0] and "mr6cu" in w[0]], [])

    def test_turn_offs_are_sent_before_turn_ons(self):
        c = self.controller()
        self.values[at("valve")] = "1"
        self.values[at("condenser_temp")] = "2"
        c.tick(T0)
        writes = self.relay_writes()
        self.assertEqual(writes[0][1], "0")


class Commands(Base):
    def test_setpoint_validated_and_saved(self):
        c = self.controller()
        self.assertTrue(c.handle_command("TargetTemp", "13"))
        self.assertEqual(c.settings["TargetTemp"], 13.0)
        self.assertEqual(self.values[sv.topic(sv.DEVICE, "TargetTemp")], "13.0")
        self.assertFalse(c.handle_command("TargetTemp", "40"))
        self.assertFalse(c.handle_command("TargetTemp", "abc"))
        self.assertEqual(c.settings["TargetTemp"], 13.0)
        self.assertEqual(json.load(open(self.state))["settings"]["TargetTemp"], 13.0)

    def test_only_settings_are_writable(self):
        c = self.controller()
        self.assertFalse(c.handle_command("OutdoorUnit", "1"))
        self.assertFalse(c.handle_command("SystemEnabled", "maybe"))
        self.assertTrue(c.handle_command("SystemEnabled", "0"))
        self.assertFalse(c.enabled)

    def test_broker_restart_restores_retained(self):
        """Брокер перезапустился и потерял retained: после переподключения уставки, SystemEnabled и описание возвращаются."""
        c = self.controller()
        c.handle_command("TargetTemp", "13")
        c.handle_command("SystemEnabled", "0")
        c.publish_meta()
        device = f"/devices/{sv.DEVICE}"
        for where in [w for w in self.values if w.startswith(device)]:
            del self.values[where]
        outdoor = []
        sv.restore_retained(c, type("Weather", (), {"republish": lambda _self: outdoor.append(True)})())
        self.assertEqual(self.values[sv.topic(sv.DEVICE, "TargetTemp")], "13.0")
        self.assertEqual(sv.to_bool(self.values[sv.topic(sv.DEVICE, "SystemEnabled")]), False)
        self.assertIn(sv.topic(sv.DEVICE, "SystemEnabled") + "/meta", self.values)
        self.assertIn(f"{device}/meta/name", self.values)
        self.assertEqual(outdoor, [True])

    def test_main_republishes_after_every_reconnect(self):
        """Связка в main(): on_connect поднимает флаг, основной цикл по нему публикует описание заново."""
        source = (ROOT / "wine_cellar" / "service.py").read_text(encoding="utf-8")
        on_connect = source[source.index("def on_connect"):source.index("def on_disconnect")]
        self.assertIn("reconnected.set()", on_connect)
        loop = source[source.index("while not stop.is_set():"):]
        self.assertIn("restore_retained(ctl, outdoor)", loop[:loop.index("ctl.tick(")])

    def test_first_start_adopts_rules_values(self):
        self.values[sv.topic(sv.DEVICE, "TargetTemp")] = "12.0"
        self.values[sv.topic(sv.DEVICE, "TargetHum")] = "70"
        self.values[sv.topic(sv.DEVICE, "TempHysteresis")] = "0.5"
        self.values[sv.topic(sv.DEVICE, "HumHysteresis")] = "2.0"
        self.values[sv.topic(sv.DEVICE, "SystemEnabled")] = "1"
        c = sv.Controller(self.bus, self.values, state_path=self.state)
        c.apply_devices(EXAMPLE)
        c.adopt_retained()
        self.assertEqual(c.settings, {"TargetTemp": 12.0, "TempHysteresis": 0.5, "TargetHum": 70.0, "HumHysteresis": 2.0})

    def test_bad_retained_value_falls_back(self):
        self.values[sv.topic(sv.DEVICE, "TargetTemp")] = "99"
        c = sv.Controller(self.bus, self.values, state_path=self.state)
        c.apply_devices(EXAMPLE)
        c.adopt_retained()
        self.assertEqual(c.settings["TargetTemp"], 12.5)


class Restart(Base):
    def test_downtime_counts_from_last_tick(self):
        """Компрессор работал, сервис упал: новый пуск не раньше паузы от момента остановки."""
        c = self.controller()
        self.values[at("room_temp")] = "13"
        self.values[at("evap_temp")] = "7"
        now = T0
        for _ in range(40):
            now += 5000
            c.tick(now)
            self.apply_writes()
        self.assertTrue(c.ctl.compressor_state)
        c.save_state()
        fan = c.ctl.evap_fan_speed
        self.values[at("compressor")] = "0"
        self.values[at("valve")] = "0"
        again = self.controller()
        self.assertEqual(again.ctl.evap_fan_speed, fan)
        later = now + 60000
        again.tick(later)
        self.assertFalse(again.ctl.compressor_state)
        again.tick(now + 481000)
        self.assertTrue(again.ctl.compressor_state)

    def test_corrupt_state_starts_clean(self):
        Path(self.state).write_text("{bad", encoding="utf-8")
        c = sv.Controller(self.bus, self.values, state_path=self.state)
        c.apply_devices(EXAMPLE)
        self.assertFalse(c.load_state())


class Alarms(unittest.TestCase):
    def test_delay_and_recovery(self):
        m = sv.AlarmMonitor()
        self.assertEqual(m.check({"LeakDetected": False}, 0), [])
        self.assertEqual(m.check({"LeakDetected": True}, 1), [])
        self.assertEqual(m.check({"LeakDetected": True}, 3), [])
        self.assertEqual(m.check({"LeakDetected": True}, 4), ["⚠ Обнаружена протечка"])
        self.assertEqual(m.check({"LeakDetected": True}, 9), [])
        self.assertEqual(m.check({"LeakDetected": False}, 10), ["✅ Протечка устранена"])

    def test_short_blip_not_reported(self):
        m = sv.AlarmMonitor()
        m.check({"LeakDetected": False}, 0)
        m.check({"LeakDetected": True}, 1)
        self.assertEqual(m.check({"LeakDetected": False}, 2), [])

    def test_active_at_start_not_repeated(self):
        m = sv.AlarmMonitor()
        self.assertEqual(m.check({"RoomHum": 50}, 0), [])
        self.assertEqual(m.check({"RoomHum": 50}, 100), [])
        self.assertEqual(m.check({"RoomHum": 70}, 101), ["✅ Влажность в норме"])

    def test_range_message_has_value(self):
        m = sv.AlarmMonitor()
        m.check({"RoomHum": 70}, 0)
        self.assertEqual(m.check({"RoomHum": 55}, 1), ["⚠ Влажность вне диапазона 55"])

    def test_no_cooling_shows_evaporator(self):
        m = sv.AlarmMonitor()
        m.check({"NoCoolingFault": False, "EvapTemp": 7}, 0)
        m.check({"NoCoolingFault": True, "EvapTemp": 13.2}, 1)
        self.assertEqual(m.check({"NoCoolingFault": True, "EvapTemp": 13.2}, 5), ["⚠ ККБ включен, а холода нет, испаритель 13.2°C"])

    def test_system_off_alarm(self):
        m = sv.AlarmMonitor()
        m.check({"SystemEnabled": True}, 0)
        self.assertEqual(m.check({"SystemEnabled": False}, 1), ["⚠ Кондиционер выключен"])

    def test_bmp_only_emoji(self):
        for alarm in sv.ALARMS:
            for text in (alarm["on"], alarm["off"]):
                self.assertTrue(all(ord(ch) < 0x10000 for ch in text))


class Interlock(unittest.TestCase):
    def test_unit_runs_stop_script(self):
        unit = (ROOT / "packaging" / "wb-winecellar.service.in").read_text(encoding="utf-8")
        self.assertIn("ExecStopPost=/bin/sh @DIR@/packaging/wb-winecellar-safe-stop.sh", unit)
        self.assertNotIn("Baseline", unit)

    def test_safe_stop_turns_off_the_right_outputs(self):
        script = (ROOT / "packaging" / "wb-winecellar-safe-stop.sh").read_text(encoding="utf-8")
        self.assertIn("python3 -m wine_cellar.devices safe-stop", script)
        self.assertEqual(set(roles.SAFE_STOP), {"compressor", "heater", "valve", "nozzles"})


if __name__ == "__main__":
    unittest.main()
