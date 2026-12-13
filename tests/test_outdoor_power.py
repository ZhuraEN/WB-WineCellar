"""Питание ККБ в простое: по умолчанию не отключается, охлаждение пускает клапан."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control, params  # noqa: E402
from tests.test_outdoor import warm  # noqa: E402
from tests.test_service import Base  # noqa: E402

KEY = "OUTDOOR_POWER_OFF_IN_IDLE"
NOW = 3600000
COOL_ROOM = dict(room_temp=12.8, intake_temp=12.8)
AT_TARGET = dict(room_temp=11.8, intake_temp=11.8)


class Param(unittest.TestCase):
    def test_switch_in_cooling_group_off_by_default(self):
        p = params.BY_KEY[KEY]
        self.assertEqual(p["group"], "Охлаждение и компрессор")
        self.assertEqual(p["title"], "Отключать питание ККБ в простое")
        self.assertEqual(p["kind"], "switch")
        self.assertEqual(p["default"], 0.0)
        self.assertIn(KEY, control.TUNABLE)

    def test_only_on_or_off(self):
        self.assertEqual(params.clean({KEY: 1}), {KEY: 1.0})
        self.assertEqual(params.clean({KEY: 0}), {})
        with self.assertRaises(ValueError):
            params.clean({KEY: 0.5})


class KeepPower(unittest.TestCase):
    def test_idle_keeps_power_and_valve_closed(self):
        res = control.CellarController().step(warm(**AT_TARGET), NOW)
        self.assertTrue(res.outputs.compressor)
        self.assertFalse(res.outputs.valve)
        self.assertFalse(res.cells["OutdoorUnit"])  # компрессор не работает, хотя питание есть
        self.assertIn("ОЖИДАНИЕ", res.cells["Status"])

    def test_switched_on_cuts_power_in_idle(self):
        res = control.CellarController({KEY: 1.0}).step(warm(**AT_TARGET), NOW)
        self.assertFalse(res.outputs.compressor)
        self.assertFalse(res.cells["OutdoorUnit"])

    def test_cooling_cycle_runs_on_valve(self):
        ctl, now = control.CellarController(), NOW
        res = ctl.step(warm(**COOL_ROOM), now)
        self.assertTrue(res.outputs.compressor and res.cells["OutdoorUnit"])
        self.assertFalse(res.outputs.valve)  # задержка открытия клапана после пуска сохраняется
        now += control.COMPRESSOR_STARTUP_DELAY_SEC * 1000
        self.assertTrue(ctl.step(warm(**COOL_ROOM), now).outputs.valve)
        now += control.COOLING_MIN_ON_SEC * 1000
        res = ctl.step(warm(**AT_TARGET), now)
        self.assertFalse(res.outputs.valve or res.cells["OutdoorUnit"])
        self.assertTrue(res.outputs.compressor)
        now += 60000
        res = ctl.step(warm(**COOL_ROOM), now)  # пауза между пусками действует и при постоянном питании
        self.assertFalse(res.outputs.valve or res.cells["OutdoorUnit"])
        self.assertGreater(res.cells["CompressorWaitSec"], 0)

    def test_frost_and_cold_crankcase_keep_valve_closed(self):
        cold = control.CellarController({"OUTDOOR_MIN_COMPRESSOR_START_TEMP": -10.0}).step(warm(outdoor_temp=-15.0), NOW)
        self.assertTrue(cold.cells["OutdoorColdBlock"])
        self.assertFalse(cold.outputs.valve or cold.cells["OutdoorUnit"])
        crank = control.CellarController().step(warm(crankcase_temp=-1.0), NOW)
        self.assertFalse(crank.outputs.valve or crank.cells["OutdoorUnit"])

    def test_power_cut_when_system_stopped(self):
        for over in (dict(system_enabled=False), dict(leak_input=False), dict(mains_ok=False)):
            res = control.CellarController().step(warm(**over), NOW)
            self.assertFalse(res.outputs.compressor, over)
            self.assertFalse(res.outputs.valve, over)


class CrankcaseStartRange(unittest.TestCase):
    def test_negative_start_temperature_allowed(self):
        key = "CRANKCASE_MIN_COMPRESSOR_START_TEMP"
        self.assertEqual((params.BY_KEY[key]["min"], params.BY_KEY[key]["max"]), (-15, 15))
        self.assertEqual(params.BY_KEY[key]["default"], control.CRANKCASE_MIN_COMPRESSOR_START_TEMP)
        self.assertEqual(params.clean({key: -15}), {key: -15.0})
        with self.assertRaises(ValueError):
            params.clean({key: -15.5})
        res = control.CellarController({key: -10.0}).step(warm(crankcase_temp=-5.0), NOW)
        self.assertTrue(res.cells["OutdoorUnit"])  # картер -5 °C при пороге -10 °C - пуск разрешён


class ServiceRelay(Base):
    def test_relay_k1_on_in_idle_by_default(self):
        c = self.controller()
        c.tick(1_800_000_000_000)
        self.assertIn(("/devices/wb-mr3_230/controls/K1/on", "1"), self.relay_writes())
        self.assertEqual(self.values["/devices/wine_cellar/controls/OutdoorUnit"], "0")

    def test_setting_shown_as_readonly_switch(self):
        """В устройстве Wiren Board - выключатель только для чтения, как IdleHumFan; следует за параметром."""
        import json
        c = self.controller()
        c.publish_meta()
        base = "/devices/wine_cellar/controls/OutdoorPowerOffInIdle"
        meta = json.loads(self.values[base + "/meta"])
        self.assertEqual((meta["type"], meta["readonly"], meta["title"]["ru"]), ("switch", True, "Отключать питание ККБ в простое"))
        c.tick(1_800_000_000_000)
        self.assertEqual(self.values[base], "0")
        c.apply_params({KEY: 1})
        c.tick(1_800_000_005_000)
        self.assertEqual(self.values[base], "1")
        c.enabled = False  # и при выключенной системе значение остаётся видно
        c.tick(1_800_000_010_000)
        self.assertEqual(self.values[base], "1")


if __name__ == "__main__":
    unittest.main()
