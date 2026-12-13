"""Увлажнение без ожидания гистерезиса: раннее при охлаждении и вентилятор в простое. Обе функции по умолчанию выключены."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control, params  # noqa: E402
from wine_cellar.control import CellarController  # noqa: E402
from tests.test_fan import cooling  # noqa: E402


EARLY = {"COOL_EARLY_HUMIDIFY_ON": 1.0}
IDLE_FAN = {"IDLE_HUM_FAN_ON": 1.0}
IDLE = dict(room_temp=12.0, intake_temp=12.0, room_dew=6.5, evap_temp=10.0)


class EarlyHumidify(unittest.TestCase):
    def setUp(self):
        self.now = 3600000

    def step(self, ctl, **over):
        res = ctl.step(cooling(**over), self.now)
        self.now += control.CONTROL_INTERVAL_S * 1000
        return res

    def cooling_ctl(self, values=None):
        ctl = CellarController(values)
        for _ in range(3):
            self.step(ctl)
        self.assertTrue(ctl.compressor_state)
        return ctl

    def test_cooling_humidifies_one_percent_below_target(self):
        ctl = self.cooling_ctl(EARLY)
        self.assertFalse(self.step(ctl, room_hum=69.5).outputs.nozzles)
        res = self.step(ctl, room_hum=69.0)
        self.assertTrue(res.outputs.nozzles)
        self.assertTrue(res.cells["EarlyHumidifying"] and res.cells["Humidifying"])
        # Ниже гистерезиса это уже обычное увлажнение - и остаётся им, когда влажность снова поднимется.
        self.assertFalse(self.step(ctl, room_hum=67.0).cells["EarlyHumidifying"])
        res = self.step(ctl, room_hum=68.5)
        self.assertTrue(res.cells["Humidifying"])
        self.assertFalse(res.cells["EarlyHumidifying"])
        # Выключается как обычно, на уставке, даже если компрессор ещё работает.
        self.assertTrue(self.step(ctl, room_hum=69.8).outputs.nozzles)
        self.assertFalse(self.step(ctl, room_hum=70.0).outputs.nozzles)

    def test_off_by_default_keeps_hysteresis(self):
        ctl = self.cooling_ctl()
        self.assertFalse(self.step(ctl, room_hum=68.5).outputs.nozzles)
        res = self.step(ctl, room_hum=67.9)
        self.assertTrue(res.outputs.nozzles)
        self.assertFalse(res.cells["EarlyHumidifying"])

    def test_without_cooling_waits_for_hysteresis(self):
        ctl = CellarController(EARLY)
        idle = dict(room_temp=12.0, intake_temp=12.0)
        self.assertFalse(self.step(ctl, room_hum=69.0, **idle).outputs.nozzles)
        self.assertFalse(self.step(ctl, room_hum=68.1, **idle).outputs.nozzles)
        self.assertTrue(self.step(ctl, room_hum=67.9, **idle).outputs.nozzles)

    def test_cold_evaporator_still_blocks_nozzles(self):
        ctl = self.cooling_ctl(EARLY)
        self.assertFalse(self.step(ctl, room_hum=69.0, evap_temp=-0.5).outputs.nozzles)

    def test_params_are_switches_in_humidity_group(self):
        for key in ("COOL_EARLY_HUMIDIFY_ON", "IDLE_HUM_FAN_ON", "HUM_NEAR_FAN_ON"):
            self.assertEqual(params.clean({key: 1}), {key: 1.0})
            with self.assertRaises(ValueError):
                params.clean({key: 0.5})
            self.assertEqual(params.DEFAULTS[key], 0.0)
        groups = {item["key"]: item["group"] for item in params.PARAMS}
        self.assertEqual({groups[k] for k in ("COOL_EARLY_HUMIDIFY_ON", "IDLE_HUM_FAN_ON", "IDLE_HUM_FAN_SPEED", "HUM_NEAR_FAN_ON", "HUM_NEAR_FAN_SPEED")}, {"Увлажнение"})


class IdleHumidityFan(unittest.TestCase):
    def setUp(self):
        self.now = 3600000

    def step(self, ctl, **over):
        res = ctl.step(cooling(**{**IDLE, **over}), self.now)
        self.now += control.CONTROL_INTERVAL_S * 1000
        return res

    def test_fan_runs_slowly_from_one_percent_until_target(self):
        ctl = CellarController(IDLE_FAN)
        self.assertFalse(self.step(ctl, room_hum=69.5).outputs.fan_relay)
        res = self.step(ctl, room_hum=69.0)
        self.assertTrue(res.outputs.fan_relay)
        self.assertEqual(res.outputs.fan_speed, control.IDLE_HUM_FAN_SPEED)
        self.assertFalse(res.outputs.nozzles or res.outputs.exhaust or res.cells["OutdoorUnit"])
        self.assertIn("ПОДДЕРЖАНИЕ ВЛАЖНОСТИ", res.cells["Status"])
        self.assertTrue(res.cells["IdleHumFan"])
        self.assertFalse(res.cells["Humidifying"])
        self.assertTrue(self.step(ctl, room_hum=69.9).outputs.fan_relay)
        self.assertFalse(self.step(ctl, room_hum=70.0).outputs.fan_relay)

    def test_off_by_default(self):
        ctl = CellarController()
        self.assertFalse(self.step(ctl, room_hum=69.0).outputs.fan_relay)

    def test_speed_is_tunable(self):
        ctl = CellarController({**IDLE_FAN, "IDLE_HUM_FAN_SPEED": 45.0})
        self.assertEqual(self.step(ctl, room_hum=69.0).outputs.fan_speed, 45.0)

    def test_cold_evaporator_would_collect_water(self):
        ctl = CellarController(IDLE_FAN)
        self.assertFalse(self.step(ctl, room_hum=69.0, evap_temp=6.0).outputs.fan_relay)
        self.assertTrue(self.step(ctl, room_hum=69.0, evap_temp=7.0).outputs.fan_relay)

    def test_hysteresis_hands_over_to_nozzles(self):
        res = self.step(CellarController(IDLE_FAN), room_hum=67.5)
        self.assertTrue(res.outputs.nozzles)
        self.assertEqual(res.outputs.fan_speed, 100)



class NearTargetFan(unittest.TestCase):
    def setUp(self):
        self.now = 3600000

    def speed(self, ctl, hum):
        res = ctl.step(cooling(**{**IDLE, "room_hum": hum}), self.now)
        self.now += control.CONTROL_INTERVAL_S * 1000
        self.assertTrue(res.outputs.nozzles)
        return res.outputs.fan_speed

    def test_slows_down_over_the_last_two_percent(self):
        ctl = CellarController({"HUM_NEAR_FAN_ON": 1.0})
        self.assertEqual(self.speed(ctl, 66.0), 100)
        self.assertEqual(self.speed(ctl, 68.0), 100)
        self.assertEqual(self.speed(ctl, 69.0), 75)
        self.assertAlmostEqual(self.speed(ctl, 69.8), 55)

    def test_speed_is_tunable(self):
        ctl = CellarController({"HUM_NEAR_FAN_ON": 1.0, "HUM_NEAR_FAN_SPEED": 70.0})
        self.speed(ctl, 66.0)
        self.assertEqual(self.speed(ctl, 69.0), 85)

    def test_off_by_default_keeps_full_speed(self):
        ctl = CellarController()
        self.speed(ctl, 66.0)
        self.assertEqual(self.speed(ctl, 69.5), 100)

    def test_minimum_speed_cannot_go_below_thirty(self):
        with self.assertRaises(ValueError):
            params.clean({"HUM_NEAR_FAN_SPEED": 20})



class IntakeGlitch(unittest.TestCase):
    def test_zero_intake_reading_does_not_start_heating(self):
        # 04.11 04:08:59: датчик обратки на одно чтение отдал 0 °C при работающем вентиляторе - включился ТЭН.
        ctl, now = CellarController(), 3600000
        base = dict(room_temp=12.0, intake_temp=11.1, room_hum=67.0, evap_temp=10.0)
        for intake in (11.1, 11.1, 0.0, 11.1):
            res = ctl.step(cooling(**{**base, "intake_temp": intake}), now)
            self.assertTrue(res.outputs.fan_relay)
            self.assertFalse(res.outputs.heater, intake)
            now += control.CONTROL_INTERVAL_S * 1000


if __name__ == "__main__":
    unittest.main()
