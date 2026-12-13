"""Датчик конденсатора вместо «картера»; необязательные датчики картера и улицы."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control, params  # noqa: E402
from tests.test_outdoor import warm  # noqa: E402
from tests.test_service import Base, T0, at  # noqa: E402
from wine_cellar import devices as roles  # noqa: E402
from tests.example import MAPPING as EXAMPLE  # noqa: E402
from wine_cellar import service as sv  # noqa: E402

NOW = 3600000
STEP = control.CONTROL_INTERVAL_S * 1000
IDLE = dict(room_temp=11.8, intake_temp=11.8)


def no_crankcase(**over):
    """Как сейчас на объекте: датчик конденсатора есть, датчика картера нет."""
    return warm(**{"crankcase_installed": False, "crankcase_temp": None, "condenser_installed": True, "condenser_temp": 18.0, **over})


class CrankcaseHeaterByOutdoor(unittest.TestCase):
    def test_cold_outside_heats_while_compressor_stands(self):
        res = control.CellarController().step(no_crankcase(outdoor_temp=5.0, **IDLE), NOW)
        self.assertTrue(res.outputs.crankcase)

    def test_warm_outside_no_heating(self):
        res = control.CellarController().step(no_crankcase(outdoor_temp=15.0, **IDLE), NOW)
        self.assertFalse(res.outputs.crankcase)

    def test_hysteresis(self):
        ctl, now, limit = control.CellarController(), NOW, control.CRANKCASE_HEAT_OUTDOOR_TEMP
        self.assertTrue(ctl.step(no_crankcase(outdoor_temp=limit, **IDLE), now).outputs.crankcase)
        self.assertTrue(ctl.step(no_crankcase(outdoor_temp=limit + 1.5, **IDLE), now + STEP).outputs.crankcase)
        self.assertFalse(ctl.step(no_crankcase(outdoor_temp=limit + 2.0, **IDLE), now + 2 * STEP).outputs.crankcase)
        self.assertFalse(ctl.step(no_crankcase(outdoor_temp=limit + 0.5, **IDLE), now + 3 * STEP).outputs.crankcase)

    def test_threshold_is_a_parameter(self):
        res = control.CellarController({"CRANKCASE_HEAT_OUTDOOR_TEMP": 0.0}).step(no_crankcase(outdoor_temp=5.0, **IDLE), NOW)
        self.assertFalse(res.outputs.crankcase)

    def test_off_while_compressor_runs(self):
        ctl = control.CellarController()
        res = ctl.step(no_crankcase(outdoor_temp=-5.0), NOW)  # тепло в погребе - пуск
        self.assertTrue(res.cells["OutdoorUnit"])
        self.assertFalse(ctl.step(no_crankcase(outdoor_temp=-5.0), NOW + STEP).outputs.crankcase)

    def test_unknown_outside_heats_while_compressor_stands(self):
        self.assertTrue(control.CellarController().step(no_crankcase(outdoor_temp=None, **IDLE), NOW).outputs.crankcase)


class StartNotBlockedWithoutCrankcase(unittest.TestCase):
    def test_cold_condenser_does_not_block_start(self):
        res = control.CellarController({"CRANKCASE_MIN_COMPRESSOR_START_TEMP": 10.0}).step(no_crankcase(condenser_temp=-12.0), NOW)
        self.assertTrue(res.cells["OutdoorUnit"])
        self.assertNotIn("ПРОГРЕВ КАРТЕРА", res.cells["Status"])

    def test_real_crankcase_still_blocks(self):
        res = control.CellarController({"CRANKCASE_MIN_COMPRESSOR_START_TEMP": 10.0}).step(
            no_crankcase(crankcase_installed=True, crankcase_temp=3.0), NOW)
        self.assertFalse(res.cells["OutdoorUnit"])
        self.assertIn("ПРОГРЕВ КАРТЕРА", res.cells["Status"])

    def test_lost_crankcase_sensor_does_not_block(self):
        res = control.CellarController({"CRANKCASE_MIN_COMPRESSOR_START_TEMP": 10.0}).step(
            no_crankcase(crankcase_installed=True, crankcase_temp=None), NOW)
        self.assertTrue(res.cells["OutdoorUnit"])


class Cells(unittest.TestCase):
    def test_condenser_cell_and_no_crankcase_cell(self):
        res = control.CellarController().step(no_crankcase(condenser_temp=23.4, **IDLE), NOW)
        self.assertEqual(res.cells["CondenserTemp"], 23.4)
        self.assertNotIn("CrankcaseTemp", res.cells)

    def test_sensor_fault_counts_only_installed(self):
        ctl, now = control.CellarController(), NOW
        res = None
        for _ in range(30):
            res = ctl.step(no_crankcase(**IDLE), now)
            now += control.SENSOR_FAULT_SEC * 1000 // 10
        self.assertFalse(res.cells["SensorFault"])
        for over in (dict(condenser_temp=None), dict(crankcase_installed=True), dict(outdoor_sensor_lost=True)):
            ctl, now = control.CellarController(), NOW
            for _ in range(30):
                res = ctl.step(no_crankcase(**IDLE, **over), now)
                now += control.SENSOR_FAULT_SEC * 1000 // 10
            self.assertTrue(res.cells["SensorFault"], over)


class Params(unittest.TestCase):
    def test_outdoor_heating_threshold(self):
        p = params.BY_KEY["CRANKCASE_HEAT_OUTDOOR_TEMP"]
        self.assertEqual((p["min"], p["max"], p["default"]), (-10, 25, control.CRANKCASE_HEAT_OUTDOOR_TEMP))
        self.assertEqual(p["group"], "Защиты")


class Service(Base):
    def test_condenser_published_crankcase_cleared(self):
        c = self.controller()
        self.values[at("condenser_temp")] = "31.5"
        self.values[sv.topic(sv.DEVICE, "CrankcaseTemp")] = "31.0"  # осталось от правил
        c.publish_meta()
        c.tick(T0)
        self.assertEqual(self.values[sv.topic(sv.DEVICE, "CondenserTemp")], "31.5")
        self.assertEqual(json.loads(self.values[sv.topic(sv.DEVICE, "CondenserTemp") + "/meta"])["title"]["ru"],
                         "Конденсатор наружного блока: температура")
        self.assertEqual(self.values[sv.topic(sv.DEVICE, "CrankcaseTemp")], "")
        self.assertEqual(self.values[sv.topic(sv.DEVICE, "CrankcaseTemp") + "/meta"], "")

    def test_outdoor_sensor_first_then_forecast(self):
        c = self.controller()
        c.outdoor = lambda: -3.0
        self.assertEqual(c.outdoor_value(), (-3.0, False))  # датчика нет - прогноз
        pair = ("wb-w1", "28-outdoor")
        c.apply_devices({**EXAMPLE, "outdoor_temp": "/".join(pair)})
        self.values[sv.topic(*pair)] = "4.5"
        self.assertEqual(c.outdoor_value(), (4.5, False))
        self.values[sv.topic(*pair)] = "-85"  # обрыв датчика
        self.assertEqual(c.outdoor_value(), (-3.0, True))
        del self.values[sv.topic(*pair)]
        self.assertEqual(c.outdoor_value(), (-3.0, True))

    def test_crankcase_sensor_when_installed(self):
        c = self.controller()
        pair = ("wb-w1", "28-crankcase")
        c.apply_devices({**EXAMPLE, "crankcase_temp": "/".join(pair)})
        self.values[sv.topic(*pair)] = "21.0"
        i = c.inputs()
        self.assertTrue(i.crankcase_installed and i.condenser_installed)
        self.assertEqual(i.crankcase_temp, 21.0)
        c.publish_meta()
        self.assertIn("title", json.loads(self.values[sv.topic(sv.DEVICE, "CrankcaseTemp") + "/meta"]))


if __name__ == "__main__":
    unittest.main()
