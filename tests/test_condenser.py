"""Проверка компрессора по конденсатору: пуск, останов, перегрев."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control, params  # noqa: E402
from wine_cellar import service as sv  # noqa: E402
from tests.test_sensors import no_crankcase  # noqa: E402

STEP = control.CONTROL_INTERVAL_S * 1000
CHECK_MS = int(control.CONDENSER_CHECK_MIN * 60000)
COOL = dict(room_temp=12.8, intake_temp=12.8, outdoor_temp=-6.0)
DONE = dict(room_temp=11.8, intake_temp=11.8, outdoor_temp=-6.0)


class Sim:
    def __init__(self, **params_):
        self.ctl, self.now, self.res = control.CellarController(params_ or None), 3_600_000, None

    def run(self, ms, cond, **room):
        """Шаги по 5 с; cond - число или функция от прошедших мс."""
        start = self.now
        while self.now - start < ms:
            value = cond(self.now - start) if callable(cond) else cond
            self.res = self.ctl.step(no_crankcase(condenser_temp=value, **room), self.now)
            self.now += STEP
        return self.res

    def until_valve(self, is_open, cond, **room):
        for _ in range(1000):
            res = self.run(STEP, cond, **room)
            if res.outputs.valve == is_open:
                return res
        raise AssertionError("клапан не переключился")


def heating(base, rise_per_min=4.0, top=27.0):
    return lambda ms: min(top, base + rise_per_min * ms / 60000)


def cooling(base, drop_per_min=2.0, low=-5.0):
    return lambda ms: max(low, base - drop_per_min * ms / 60000)


class Start(unittest.TestCase):
    def test_normal_cycle_no_faults_power_kept(self):
        s = Sim()
        s.until_valve(True, 10.0, **COOL)
        res = s.run(CHECK_MS + STEP, heating(10.0), **COOL)
        self.assertFalse(res.cells["CompressorNoStartFault"])
        s.run(control.COOLING_MIN_ON_SEC * 1000, 27.0, **COOL)
        s.until_valve(False, 27.0, **DONE)
        res = s.run(CHECK_MS + STEP, cooling(27.0), **DONE)
        self.assertFalse(res.cells["CompressorNoStopFault"])
        self.assertTrue(res.outputs.compressor)  # питание ККБ в простое остаётся
        self.assertNotIn("КОМПРЕССОР", res.cells["Status"])

    def test_cold_condenser_after_check_time_is_fault(self):
        s = Sim()
        s.until_valve(True, 10.0, **COOL)
        res = s.run(CHECK_MS - 2 * STEP, 10.5, **COOL)
        self.assertFalse(res.cells["CompressorNoStartFault"])  # рано судить
        res = s.run(3 * STEP, 10.5, **COOL)
        self.assertTrue(res.cells["CompressorNoStartFault"])
        self.assertIn("КОМПРЕССОР НЕ ЗАПУСТИЛСЯ", res.cells["Status"])
        res = s.run(STEP, 25.0, **COOL)  # пошёл
        self.assertFalse(res.cells["CompressorNoStartFault"])

    def test_already_hot_condenser_counts_as_running(self):
        s = Sim()
        s.until_valve(True, 25.0, **COOL)  # повторный пуск, конденсатор ещё тёплый
        res = s.run(CHECK_MS + STEP, 26.0, **COOL)  # на 32 °C горячее улицы
        self.assertFalse(res.cells["CompressorNoStartFault"])

    def test_rise_is_a_parameter(self):
        s, warm_out = Sim(CONDENSER_RUN_RISE=15.0), {**COOL, "outdoor_temp": 5.0}
        s.until_valve(True, 10.0, **warm_out)
        res = s.run(CHECK_MS + STEP, heating(10.0, 2.0), **warm_out)  # +10 °C за 5 мин, горячее улицы лишь на 15 °C
        self.assertTrue(res.cells["CompressorNoStartFault"])


class Stop(unittest.TestCase):
    def stopped(self, cond_after, **params_):
        s = Sim(**params_)
        s.until_valve(True, 10.0, **COOL)
        s.run(control.COOLING_MIN_ON_SEC * 1000, heating(10.0), **COOL)
        s.until_valve(False, 27.0, **DONE)
        return s, s.run(CHECK_MS + STEP, cond_after, **DONE)

    def test_condenser_stays_hot_cuts_power(self):
        s, res = self.stopped(26.5)
        self.assertTrue(res.cells["CompressorNoStopFault"])
        self.assertFalse(res.outputs.compressor)  # питание ККБ снято
        self.assertIn("КОМПРЕССОР НЕ ОСТАНОВИЛСЯ", res.cells["Status"])
        res = s.run(10 * 60000, 26.0, **DONE)  # остаётся до следующего пуска, повторно не проверяется
        self.assertTrue(res.cells["CompressorNoStopFault"])
        self.assertFalse(res.outputs.compressor)

    def test_event_logged_once(self):
        s = Sim()
        s.until_valve(True, 10.0, **COOL)
        s.run(control.COOLING_MIN_ON_SEC * 1000, heating(10.0), **COOL)
        s.until_valve(False, 27.0, **DONE)
        events = []
        start = s.now
        while s.now - start < 2 * CHECK_MS:
            events += s.ctl.step(no_crankcase(condenser_temp=26.5, **DONE), s.now).events
            s.now += STEP
        self.assertEqual([code for _l, code, _m in events], ["CONDENSER"])

    def test_next_start_clears_and_powers(self):
        s, _ = self.stopped(26.5)
        s.run(control.COOLING_MIN_OFF_SEC * 1000, 26.0, **DONE)
        res = s.run(STEP, 20.0, **COOL)
        self.assertTrue(res.cells["OutdoorUnit"])
        self.assertTrue(res.outputs.compressor)
        self.assertFalse(res.cells["CompressorNoStopFault"])

    def test_warming_later_by_sun_is_not_a_fault(self):
        s, res = self.stopped(cooling(27.0))
        self.assertFalse(res.cells["CompressorNoStopFault"])
        res = s.run(2 * CHECK_MS, 35.0, **DONE)
        self.assertFalse(res.cells["CompressorNoStopFault"])

    def test_power_off_mode_also_reports(self):
        _, res = self.stopped(26.5, OUTDOOR_POWER_OFF_IN_IDLE=1.0)
        self.assertTrue(res.cells["CompressorNoStopFault"])
        self.assertFalse(res.outputs.compressor)


class OverheatAndNoSensor(unittest.TestCase):
    def test_overheat(self):
        s = Sim()
        s.until_valve(True, 10.0, **COOL)
        self.assertFalse(s.run(STEP, 59.0, **COOL).cells["CondenserOverheat"])
        res = s.run(STEP, 61.0, **COOL)
        self.assertTrue(res.cells["CondenserOverheat"])
        self.assertIn("ПЕРЕГРЕВ КОНДЕНСАТОРА", res.cells["Status"])

    def test_no_condenser_data_no_faults(self):
        s = Sim()
        s.until_valve(True, None, **COOL)
        res = s.run(CHECK_MS + STEP, None, **COOL)
        self.assertFalse(res.cells["CompressorNoStartFault"] or res.cells["CondenserOverheat"])

    def test_system_off_clears(self):
        s = Sim()
        s.until_valve(True, 10.0, **COOL)
        s.run(CHECK_MS + STEP, 10.0, **COOL)
        res = s.ctl.step(no_crankcase(condenser_temp=10.0, system_enabled=False, **COOL), s.now)
        self.assertFalse(res.cells["CompressorNoStartFault"] or res.cells["CompressorNoStopFault"])


class Wiring(unittest.TestCase):
    def test_params_cells_alarms(self):
        for key in ("CONDENSER_CHECK_MIN", "CONDENSER_RUN_RISE", "CONDENSER_STOP_DROP", "CONDENSER_MAX_TEMP"):
            self.assertEqual(params.BY_KEY[key]["default"], getattr(control, key))
            self.assertEqual(params.BY_KEY[key]["group"], "Защиты")
        cells = {a["cell"] for a in sv.ALARMS}
        for cell in ("CompressorNoStartFault", "CompressorNoStopFault", "CondenserOverheat"):
            self.assertIn(cell, sv.READONLY)
            self.assertIn(cell, cells)


if __name__ == "__main__":
    unittest.main()
