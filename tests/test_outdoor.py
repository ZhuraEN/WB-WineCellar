"""Наружная температура: запрет пуска компрессора в мороз и ряд на графике."""
import sqlite3
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control, params, web, weather  # noqa: E402
from tests.test_service import Base  # noqa: E402

STEP = control.CONTROL_INTERVAL_S * 1000


def warm(**over):
    base = dict(target_temp=12.0, temp_hyst=0.5, target_hum=70.0, hum_hyst=2.0, room_temp=12.8, room_hum=70.0, room_dew=7.0,
                intake_temp=12.8, intake_dew=6.0, supply_temp=9.0, supply_dew=4.0, evap_temp=7.5, crankcase_temp=20.0, leak_input=True)
    base.update(over)
    return control.Inputs(**base)


class ColdStart(unittest.TestCase):
    def run_steps(self, ctl, n, **over):
        res, now = None, getattr(self, "now", 3600000)
        for _ in range(n):
            res = ctl.step(warm(**over), now)
            now += STEP
        self.now = now
        return res

    def test_cold_outside_blocks_start(self):
        res = self.run_steps(control.CellarController({"OUTDOOR_MIN_COMPRESSOR_START_TEMP": -10.0}), 3, outdoor_temp=-15.0)
        self.assertFalse(res.cells["OutdoorUnit"])
        self.assertFalse(res.outputs.valve)
        self.assertTrue(res.cells["OutdoorColdBlock"])
        self.assertIn("ХОЛОДНО СНАРУЖИ", res.cells["Status"])

    def test_switched_off_allows_start_in_frost(self):
        ctl = control.CellarController({"OUTDOOR_COLD_BLOCK_ON": 0.0, "OUTDOOR_MIN_COMPRESSOR_START_TEMP": -10.0})
        res = ctl.step(warm(outdoor_temp=-25.0), 3600000)
        self.assertTrue(res.outputs.compressor)
        self.assertFalse(res.cells["OutdoorColdBlock"])

    def test_switch_accepts_only_on_or_off(self):
        self.assertEqual(params.clean({"OUTDOOR_COLD_BLOCK_ON": 0}), {"OUTDOOR_COLD_BLOCK_ON": 0.0})
        with self.assertRaises(ValueError):
            params.clean({"OUTDOOR_COLD_BLOCK_ON": 0.5})

    def test_warmer_or_unknown_allows_start(self):
        for t in (-5.0, None):
            res = control.CellarController({"OUTDOOR_MIN_COMPRESSOR_START_TEMP": -10.0}).step(warm(outdoor_temp=t), 3600000)
            self.assertTrue(res.outputs.compressor, t)
            self.assertFalse(res.cells["OutdoorColdBlock"])

    def test_running_compressor_finishes_cycle(self):
        ctl = control.CellarController({"OUTDOOR_MIN_COMPRESSOR_START_TEMP": -10.0})
        self.run_steps(ctl, 2, outdoor_temp=0.0)
        res = self.run_steps(ctl, 3, outdoor_temp=-20.0)
        self.assertTrue(res.outputs.compressor)
        self.assertFalse(res.cells["OutdoorColdBlock"])


class Timers(unittest.TestCase):
    def test_pause_hold_and_purge_left(self):
        ctl = control.CellarController({"OUTDOOR_POWER_OFF_IN_IDLE": 1.0})
        now = 3600000
        res = ctl.step(warm(), now)  # пуск сразу: компрессор раньше не работал
        self.assertTrue(res.outputs.compressor)
        self.assertEqual(res.cells["StartupLeftSec"], control.COMPRESSOR_STARTUP_DELAY_SEC)
        now += 60000
        res = ctl.step(warm(room_temp=11.8, intake_temp=11.8), now)  # уставка достигнута через минуту - дорабатывает
        self.assertTrue(res.outputs.compressor)
        self.assertEqual(res.cells["CompressorHoldSec"], control.COOLING_MIN_ON_SEC - 60)
        now += (control.COOLING_MIN_ON_SEC - 60) * 1000
        res = ctl.step(warm(room_temp=11.8, intake_temp=11.8), now)
        self.assertFalse(res.outputs.compressor)
        now += 100000
        res = ctl.step(warm(), now)  # снова тепло, но пауза между пусками
        self.assertFalse(res.outputs.compressor)
        self.assertEqual(res.cells["CompressorWaitSec"], control.COOLING_MIN_OFF_SEC - 100)


class Freshness(unittest.TestCase):
    def test_failed_update_drops_temperature(self):
        svc = weather.WeatherService(lambda *a: None, lambda: {**params.DEFAULTS, "WEATHER_LAT": 55.75, "WEATHER_LON": 37.62}, lambda: "", threading.Event())
        svc.last_temp, svc.last_ok_at = -12.0, time.time()
        real, weather.fetch = weather.fetch, lambda *a, **k: None
        try:
            svc.update()
        finally:
            weather.fetch = real
        self.assertIsNone(svc.outdoor_temp())

    def test_old_forecast_is_ignored(self):
        svc = weather.WeatherService(lambda *a: None, lambda: {}, lambda: "", threading.Event())
        self.assertIsNone(svc.outdoor_temp())
        svc.last_temp, svc.last_ok_at = -12.0, 1000.0
        self.assertEqual(svc.outdoor_temp(now=1000.0 + 600), -12.0)
        self.assertIsNone(svc.outdoor_temp(now=1000.0 + weather.OUTDOOR_FRESH_S + 1))


class ServicePassesOutdoor(Base):
    def test_service_blocks_start_by_forecast(self):
        c = self.controller()
        c.apply_params({"OUTDOOR_MIN_COMPRESSOR_START_TEMP": -10, "OUTDOOR_POWER_OFF_IN_IDLE": 1})
        c.outdoor = lambda: -15.0
        for name, value in (("room_temp", "12.8"), ("intake_temp", "12.8"), ("evap_temp", "7.5"), ("condenser_temp", "20")):
            self.values[web_topic(name)] = value
        c.tick(3_600_000_000)
        self.assertTrue(c.cells["OutdoorColdBlock"])
        self.assertNotIn(("/devices/wb-mr3_230/controls/K1/on", "1"), [(w, p) for w, p, _r in self.bus.sent])


def web_topic(name):
    from wine_cellar import service as sv
    from tests.test_service import at
    return at(name)


class ChartSeries(unittest.TestCase):
    def test_outdoor_series_comes_from_weather_device(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE channels (int_id INTEGER PRIMARY KEY, device TEXT, control TEXT)")
        db.executemany("INSERT INTO channels VALUES (?,?,?)", [(1, web.CTRL, "RoomTemp"), (2, "wine_cellar_weather", "OutdoorTemp")])
        self.assertEqual(web.channel_ids(db, ["RoomTemp", "OutdoorTemp"]), {"RoomTemp": 1, "OutdoorTemp": 2})

    def test_outdoor_bucket_not_finer_than_half_hour(self):
        self.assertEqual(web.HistoryCache("1h", "/nonexistent").fine.get("OutdoorTemp"), 900000)
        self.assertNotIn("OutdoorTemp", web.HistoryCache("30d", "/nonexistent").fine)


if __name__ == "__main__":
    unittest.main()
