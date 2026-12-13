"""Меню «Устройства»: роли, автоопределение каналов, назначения в сервисе и на странице."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from wine_cellar import control, web  # noqa: E402
from wine_cellar import devices as roles  # noqa: E402
from tests.example import MAPPING as EXAMPLE  # noqa: E402
from wine_cellar import service as sv  # noqa: E402
from tests.test_service import Base, T0, at  # noqa: E402

# Описания каналов - как их публикуют драйверы Wiren Board на этом контроллере.
BUS = {
    "wb-msw-v4_50": {"title": "Датчик в винном погребе", "controls": {
        "Temperature": {"meta": {"type": "value", "units": "deg C", "readonly": True}, "value": "12.1"},
        "Humidity": {"meta": {"type": "value", "units": "%, RH", "readonly": True}, "value": "68"},
        "Dew Point": {"meta": {"type": "temperature", "readonly": True}, "value": "6.3"},
        "CO2": {"meta": {"type": "concentration", "readonly": True}, "value": "640"},
        "Air Quality (VOC)": {"meta": {"type": "value", "units": "ppb", "readonly": True}, "value": "120"},
        "Sound Level": {"meta": {"type": "sound_level", "readonly": True}, "value": "40"},
        "Illuminance": {"meta": {"type": "lux", "readonly": True}, "value": "0"},
        "Current Motion": {"meta": {"type": "value", "readonly": True}, "value": "10"}}},
    "HTE.Vx-RS485_1": {"title": "Воздух подаваемый", "controls": {
        "air_temperature": {"meta": {"type": "value", "units": "deg C", "readonly": True}, "value": "9.0"},
        "relative_humidity": {"meta": {"type": "value", "units": "%", "readonly": True,
                                       "title": {"en": "Relative Humidity"}}, "value": "80"}}},
    "wb_ups_v3_206": {"title": "Резервное питание", "controls": {
        "battery_status": {"meta": {"type": "value", "readonly": True}, "value": "1"},
        "battery_charge_level": {"meta": {"type": "value", "units": "%", "readonly": True}, "value": "100"}}},
    "wb-mr3_230": {"title": "Блок силовых реле", "controls": {
        "K1": {"meta": {"type": "switch", "readonly": False}, "value": "1"},
        "K2": {"meta": {"type": "switch", "readonly": False}, "value": "0"}}},
    "wb-gpio": {"title": "Discrete I/O", "controls": {
        "W1_IN": {"meta": {"type": "switch", "readonly": True}, "value": "1"}}},
    "wb-mao4_9": {"title": "Блок управления вентилятором", "controls": {
        "Channel 1 Dimming Level": {"meta": {"type": "range", "max": 100, "readonly": False}, "value": "60"}}},
    "buzzer": {"title": "Зуммер", "controls": {
        "enabled": {"meta": {"type": "switch"}, "value": "0"}, "frequency": {"meta": {"type": "range", "max": 7000}, "value": "3000"},
        "volume": {"meta": {"type": "range", "max": 100}, "value": "10"}}},
    "wine_cellar": {"title": "Свой", "controls": {
        "RoomTemp": {"meta": {"type": "value", "units": "deg C", "readonly": True}, "value": "12.1"}}},
}


def values(role, found=BUS):
    return [o["value"] for o in roles.catalog(found)[role]]


class Catalog(unittest.TestCase):
    def test_every_role_maps_to_a_controller_field(self):
        fields = set(control.Inputs.__dataclass_fields__) | set(control.Outputs.__dataclass_fields__)
        for r in roles.ROLES:
            if not r.get("device"):
                self.assertIn(r["key"], fields)
        self.assertEqual(set(EXAMPLE), set(roles.BY_KEY))

    def test_temperatures_without_own_cells(self):
        temps = values("room_temp")
        self.assertIn("wb-msw-v4_50/Temperature", temps)
        self.assertIn("wb-msw-v4_50/Dew Point", temps)
        self.assertIn("HTE.Vx-RS485_1/air_temperature", temps)
        self.assertFalse([t for t in temps if t.startswith("WineCellar_")])
        self.assertNotIn("wb-msw-v4_50/Humidity", temps)

    def test_dew_point_sorted_by_role(self):
        self.assertEqual(values("room_temp")[-1], "wb-msw-v4_50/Dew Point")
        self.assertEqual(values("room_dew")[0], "wb-msw-v4_50/Dew Point")
        self.assertIn("room_dew", roles.SENSOR_KEYS)

    def test_relay_modules_first(self):
        found = {**BUS, "wb-gpio": {"title": "Discrete I/O", "controls": {
            "5V_OUT": {"meta": {"type": "switch", "readonly": False}, "value": "1"}}}}
        self.assertEqual(values("valve", found)[:2], ["wb-mr3_230/K1", "wb-mr3_230/K2"])

    def test_humidity_not_battery_percent(self):
        hum = values("supply_hum")
        self.assertEqual(hum[0], "wb-msw-v4_50/Humidity")
        self.assertIn("HTE.Vx-RS485_1/relative_humidity", hum)
        self.assertNotIn("wb_ups_v3_206/battery_charge_level", hum)

    def test_relays_inputs_levels(self):
        self.assertEqual(values("compressor"), values("valve"))
        self.assertIn("wb-mr3_230/K1", values("compressor"))
        self.assertNotIn("wb-gpio/W1_IN", values("compressor"))
        self.assertEqual(values("leak_input"), ["wb-gpio/W1_IN"])
        self.assertEqual(values("fan_speed")[0], "wb-mao4_9/Channel 1 Dimming Level")
        self.assertNotIn("buzzer/frequency", values("fan_speed"))

    def test_air_quality_and_presence(self):
        self.assertEqual(values("room_co2"), ["wb-msw-v4_50/CO2"])
        self.assertEqual(values("room_voc"), ["wb-msw-v4_50/Air Quality (VOC)"])
        self.assertEqual(values("room_motion")[0], "wb-msw-v4_50/Current Motion")
        self.assertEqual(values("room_sound"), ["wb-msw-v4_50/Sound Level"])
        self.assertEqual(values("room_illuminance"), ["wb-msw-v4_50/Illuminance"])

    def test_whole_devices(self):
        self.assertEqual(values("buzzer"), ["buzzer"])
        self.assertEqual(values("ups"), ["auto", "wb_ups_v3_206"])

    def test_label_shows_device_channel_and_value(self):
        option = roles.catalog(BUS)["room_temp"]
        item = next(o for o in option if o["value"] == "wb-msw-v4_50/Temperature")
        self.assertEqual(item["label"], "Датчик в винном погребе → Temperature")
        self.assertEqual(item["current"], "12.1")


class Clean(unittest.TestCase):
    def test_legacy_is_valid(self):
        self.assertEqual(roles.clean(dict(EXAMPLE)), EXAMPLE)

    def test_required_cannot_be_empty(self):
        with self.assertRaisesRegex(ValueError, "Температура испарителя"):
            roles.clean({**EXAMPLE, "evap_temp": ""})

    def test_one_relay_one_role(self):
        with self.assertRaisesRegex(ValueError, "Один канал на две роли"):
            roles.clean({**EXAMPLE, "heater": EXAMPLE["compressor"]})

    def test_unknown_role(self):
        with self.assertRaises(ValueError):
            roles.clean({**EXAMPLE, "toaster": "x/y"})

    def test_resolve(self):
        fresh = roles.resolve(None)  # новая установка: ничего не выбрано, кроме зуммера и ИБП
        self.assertEqual({k: v for k, v in fresh.items() if v}, {"buzzer": "buzzer", "ups": "auto"})
        self.assertEqual(roles.missing_required(fresh), roles.REQUIRED_KEYS)
        saved = roles.resolve({"room_temp": "a/b"})
        self.assertEqual(saved["room_temp"], "a/b")
        self.assertEqual(saved["evap_temp"], "")  # раздел есть - чего нет в нём, то не назначено


class Service(Base):
    def test_reassigned_sensor_is_read(self):
        c = self.controller()
        c.apply_devices({**EXAMPLE, "room_temp": "wb-w1/28-room"})
        self.values["/devices/wb-w1/controls/28-room"] = "14.5"
        self.assertEqual(c.inputs().room_temp, 14.5)
        self.assertIn("/devices/wb-w1/controls/28-room", c.topics())
        self.assertNotIn(at("room_temp"), c.topics())

    def test_dew_point_computed_without_sensor(self):
        c = self.controller()
        c.apply_devices({**EXAMPLE, "room_dew": "", "intake_dew": "", "supply_dew": ""})
        self.values[at("room_temp")], self.values[at("room_hum")] = "12", "70"
        self.assertAlmostEqual(c.inputs().room_dew, 6.7, delta=0.1)
        self.assertIsNone(sv.dew_point(12, None))

    def test_relay_taken_off_role_is_turned_off(self):
        c = self.controller()
        self.values[at("heater")] = "1"
        c.apply_devices({**EXAMPLE, "heater": "wb-mr6cu_13/K5"})
        self.assertIn((at("heater") + "/on", "0"), self.relay_writes())

    def test_relay_moved_between_roles_is_not_switched(self):
        c = self.controller()
        self.values[at("exhaust")] = "1"
        c.apply_devices({**EXAMPLE, "exhaust": "", "heater": EXAMPLE["exhaust"], })
        self.assertNotIn((at("exhaust") + "/on", "0"), self.relay_writes())

    def test_unconfigured_stops_everything(self):
        c = self.controller()
        self.values[at("room_temp")] = "15"
        for n in roles.RELAY_KEYS:
            self.values[at(n)] = "1"
        c.apply_devices({**EXAMPLE, "evap_temp": ""})
        self.bus.sent.clear()
        result = c.tick(T0)
        self.assertTrue(result.cells["Status"].startswith("НЕ НАСТРОЕНО"))
        self.assertFalse(result.outputs.valve or result.outputs.heater or result.outputs.nozzles)
        self.assertIn((at("valve") + "/on", "0"), self.relay_writes())

    def test_optional_relay_absent_is_not_written(self):
        c = self.controller()
        c.apply_devices({**EXAMPLE, "nozzles": "", "exhaust": ""})
        c.tick(T0)
        self.assertFalse([w for w, _ in self.relay_writes() if w.startswith(at("nozzles")) or w.startswith(at("exhaust"))])

    def test_no_buzzer_no_ups(self):
        c = self.controller()
        self.values["/devices/wb_ups_v3_206/controls/battery_status"] = "2"
        c.apply_devices({**EXAMPLE, "buzzer": "", "ups": ""})
        c.update_mains(T0)
        self.assertIsNone(c.mains_ok)
        c.write_buzzer(control.Buzzer(enabled=True))
        self.assertEqual(self.bus.sent, [])

    def test_ups_auto_and_explicit(self):
        c = self.controller()
        self.values["/devices/wb_ups_v3_206/controls/battery_status"] = "1"
        self.assertIsNotNone(c.ups_values())
        c.apply_devices({**EXAMPLE, "ups": "wb_ups_v3_7"})
        self.assertIsNone(c.ups_values())


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = os.path.join(self.dir.name, "settings.json")
        self.addCleanup(self.dir.cleanup)

    def test_web_saves_and_service_reads(self):
        s = web.SettingsStore(self.path)
        self.assertEqual(s.devices(), roles.resolve(None))
        s.save_devices({**EXAMPLE, "outdoor_temp": "wb-w1/28-out"})
        self.assertEqual(sv.SettingsReader(self.path).devices()["outdoor_temp"], "wb-w1/28-out")

    def test_safe_stop_lists_assigned_relays(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"devices": {**EXAMPLE, "heater": "", "valve": "wb-mr6cu_13/K6"}}, f)
        out = subprocess.run([sys.executable, "-m", "wine_cellar.devices", "safe-stop"], cwd=ROOT, capture_output=True,
                             text=True, encoding="utf-8", env={**os.environ, "WINE_CELLAR_SETTINGS": self.path, "PYTHONIOENCODING": "utf-8"}, check=True).stdout
        topics = [line.split("\t")[0] for line in out.splitlines()]
        self.assertEqual(topics, ["/devices/wb-mr6cu_13/controls/K6/on", at("compressor") + "/on", at("nozzles") + "/on"])


class LiveCatalog(unittest.TestCase):
    def test_messages_build_catalog(self):
        live = web.LiveState()
        live.note_device("/devices/wb-mai6_2/meta", json.dumps({"title": {"ru": "Датчики установки"}}))
        live.note_device("/devices/wb-mai6_2/controls/IN 3 Temperature/meta", json.dumps({"type": "value", "units": "deg C", "readonly": True}))
        live.note_device("/devices/wb-mai6_2/controls/IN 3 Temperature", "5.5")
        snap = live.devices_snapshot()
        self.assertEqual(snap["wb-mai6_2"]["title"], "Датчики установки")
        self.assertEqual(snap["wb-mai6_2"]["controls"]["IN 3 Temperature"]["value"], "5.5")
        self.assertIn("wb-mai6_2/IN 3 Temperature", values("evap_temp", snap))
        live.note_device("/devices/wb-mai6_2/controls/IN 3 Temperature/meta", "")
        self.assertNotIn("IN 3 Temperature", live.devices_snapshot()["wb-mai6_2"]["controls"])


if __name__ == "__main__":
    unittest.main()
