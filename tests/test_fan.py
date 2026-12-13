"""Вентилятор в чистом охлаждении: поток держит приток не ниже точки росы обратки."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control  # noqa: E402
from wine_cellar.control import CellarController, Inputs  # noqa: E402


def cooling(**over):
    base = dict(target_temp=12.0, temp_hyst=0.5, target_hum=70.0, hum_hyst=2.0, room_temp=12.6, room_hum=70.0, room_dew=7.0,
                intake_temp=12.6, intake_hum=70.0, intake_dew=6.0, supply_temp=7.0, supply_hum=80.0, supply_dew=4.0,
                evap_temp=7.5, crankcase_temp=20.0, leak_input=True)
    base.update(over)
    return Inputs(**base)


class CoolingFan(unittest.TestCase):
    def run_cycle(self, steps, start_speed=None, **over):
        ctl = CellarController()
        if start_speed is not None:
            ctl.evap_fan_speed = start_speed
        now, speeds = 3600000, []
        for _ in range(steps):
            res = ctl.step(cooling(**over), now)
            speeds.append(res.outputs.fan_speed)
            now += control.CONTROL_INTERVAL_S * 1000
        return speeds

    def test_starts_high_even_with_low_inherited_speed(self):
        speeds = self.run_cycle(3, start_speed=10.0, supply_temp=13.0)
        self.assertEqual(speeds[0], control.COOL_FAN_MIN)

    def test_warm_coil_at_start_does_not_slow_the_fan(self):
        speeds = self.run_cycle(60, evap_temp=10.2, supply_temp=13.0)
        self.assertEqual(min(speeds), control.COOL_FAN_MIN)

    def test_margin_zero_keeps_previous_behaviour(self):
        ctl = CellarController({"COOL_SUPPLY_MIN_MARGIN": 0.0})
        now, speeds = 3600000, []
        for _ in range(30):
            speeds.append(ctl.step(cooling(supply_temp=7.0), now).outputs.fan_speed)
            now += control.CONTROL_INTERVAL_S * 1000
        self.assertEqual(set(speeds), {control.COOL_FAN_MIN})

    def test_cold_supply_speeds_the_fan_up_to_the_limit(self):
        speeds = self.run_cycle(60, supply_temp=5.0)
        self.assertEqual(speeds[-1], 100)

    def test_warm_supply_lowers_only_to_the_minimum(self):
        speeds = self.run_cycle(60, start_speed=100.0, supply_temp=12.0)
        self.assertLess(speeds[-1], speeds[0])
        self.assertEqual(speeds[-1], control.COOL_FAN_MIN)

    def test_speed_holds_inside_the_band(self):
        speeds = self.run_cycle(30, start_speed=85.0, supply_temp=9.5)
        self.assertEqual(set(speeds), {85.0})

    def test_supply_below_margin_speeds_up(self):
        # Приток выше точки росы, но меньше чем на запас: вентилятор разгоняется, испаритель теплеет.
        speeds = self.run_cycle(60, supply_temp=7.0)
        self.assertEqual(speeds[-1], 100)

    def test_dehumidifying_can_still_go_below_the_cooling_minimum(self):
        ctl = CellarController()
        ctl.evap_fan_speed = 70.0
        now, res = 3600000, None
        for _ in range(60):
            res = ctl.step(cooling(room_hum=75.0, intake_dew=5.0, evap_temp=6.0), now)
            now += control.CONTROL_INTERVAL_S * 1000
        self.assertLess(res.outputs.fan_speed, control.COOL_FAN_MIN)


if __name__ == "__main__":
    unittest.main()
