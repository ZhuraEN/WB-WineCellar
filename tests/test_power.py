"""Сетевое питание по ИБП: безопасное состояние реле, задержки, уведомления."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control  # noqa: E402
from wine_cellar import service as sv  # noqa: E402
from tests.test_service import Base, at  # noqa: E402

UPS = "/devices/wb_ups_v3_206/controls/"
STEP = control.CONTROL_INTERVAL_S * 1000


class ControlLogic(unittest.TestCase):
    def inputs(self, **over):
        base = dict(target_temp=12.0, temp_hyst=0.5, target_hum=70.0, hum_hyst=2.0, room_temp=12.8, room_hum=70.0, room_dew=7.0,
                    intake_temp=12.8, intake_dew=6.0, supply_temp=9.0, supply_dew=4.0, evap_temp=7.5, crankcase_temp=3.0, room_co2=1500.0, leak_input=True)
        base.update(over)
        return control.Inputs(**base)

    def test_mains_lost_switches_everything_off(self):
        ctl = control.CellarController()
        ctl.step(self.inputs(), 3600000)
        res = ctl.step(self.inputs(mains_ok=False), 3605000)
        o = res.outputs
        self.assertEqual((o.compressor, o.valve, o.heater, o.nozzles, o.fan_relay, o.exhaust, o.crankcase, o.fan_speed),
                         (False, False, False, False, False, False, False, 0))
        self.assertTrue(res.cells["MainsLost"])
        self.assertIn("НЕТ СЕТЕВОГО ПИТАНИЯ", res.cells["Status"])

    def test_unknown_mains_changes_nothing(self):
        a = control.CellarController().step(self.inputs(), 3600000).outputs
        b = control.CellarController().step(self.inputs(mains_ok=True), 3600000).outputs
        self.assertEqual(a, b)
        self.assertTrue(a.exhaust)


class ServiceMains(Base):
    def setUp(self):
        super().setUp()
        self.values.update({UPS + "battery_status": "1", UPS + "input_voltage": "23.7", UPS + "battery_charge_level": "100"})
        self.c = self.controller()
        self.now = 3_600_000_000

    def run_for(self, seconds):
        """Циклы управления на протяжении seconds: первое показание и затем каждые 5 с."""
        for _ in range(int(seconds * 1000 // STEP) + 1):
            self.c.tick(self.now)
            self.apply_writes()
            self.now += STEP

    def relay(self, name):
        return self.values[at(name)]

    def test_loss_and_return_with_delays(self):
        self.run_for(10)
        self.assertTrue(self.c.mains_ok)
        self.values[UPS + "battery_status"] = "2"
        self.values[UPS + "battery_charge_level"] = "97"
        self.run_for(0)
        self.assertTrue(self.c.mains_ok, "раньше задержки пропадания")
        self.run_for(0)
        self.assertFalse(self.c.mains_ok)
        self.assertEqual(self.values[sv.topic(sv.DEVICE, "MainsLost")], "1")
        self.assertTrue(any("Нет сетевого питания" in n and "97%" in n for n in self.notes), self.notes)
        self.values[UPS + "battery_status"] = "0"
        self.run_for(30)
        self.values[UPS + "battery_status"] = "2"  # сеть моргнула - отсчёт возвращения заново
        self.run_for(0)
        self.values[UPS + "battery_status"] = "0"
        self.run_for(55)
        self.assertFalse(self.c.mains_ok)
        self.run_for(0)
        self.assertTrue(self.c.mains_ok)
        self.assertTrue(any("Сетевое питание есть" in n for n in self.notes), self.notes)

    def test_low_input_voltage_counts_as_loss(self):
        self.run_for(5)
        self.values[UPS + "input_voltage"] = "12"
        self.run_for(10)
        self.assertFalse(self.c.mains_ok)
        self.assertEqual(self.relay("compressor"), "0")

    def test_low_battery_alarm_only_without_mains(self):
        self.values[UPS + "battery_charge_level"] = "20"
        self.run_for(10)
        self.assertFalse(any("Заряд ИБП" in n for n in self.notes))
        self.values[UPS + "battery_status"] = "2"
        self.run_for(10)
        self.assertTrue(any("Заряд ИБП 20%" in n for n in self.notes), self.notes)

    def test_without_ups_nothing_changes(self):
        for name in ("battery_status", "input_voltage", "battery_charge_level"):
            del self.values[UPS + name]
        self.run_for(10)
        self.assertIsNone(self.c.mains_ok)
        self.assertNotEqual(self.values.get(sv.topic(sv.DEVICE, "MainsLost")), "1")


class LateTelegram(unittest.TestCase):
    def test_retries_and_marks_late_message(self):
        sent, calls = [], []

        def sender(cfg, text):
            calls.append(text)
            if len(calls) < 3:
                return "нет связи"
            sent.append(text)
            return None
        sv.TELEGRAM_RETRY_S, sv.TELEGRAM_LATE_S = 0.01, 0
        try:
            n = sv.Notifier(lambda: {"enabled": True}, sender)
            n.start()
            n.send("Нет сетевого питания")
            for _ in range(300):
                if sent:
                    break
                import time
                time.sleep(0.01)
        finally:
            sv.TELEGRAM_RETRY_S, sv.TELEGRAM_LATE_S = 60, 120
        self.assertEqual(len(calls), 3)
        self.assertRegex(sent[0], r"^Нет сетевого питания \(в \d\d:\d\d\)$")


if __name__ == "__main__":
    unittest.main()
