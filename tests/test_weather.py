"""Погода снаружи: разбор ответа Open-Meteo, окно осадков, запасной путь через прокси, устройство в MQTT."""
import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import params, weather  # noqa: E402


def answer(rain=0.0, precipitation=(0, 0, 0.2, 0.3, 0, 0)):
    times = [f"2026-11-03T{h:02d}:{m:02d}" for h in (22, 23) for m in (0, 15, 30)][:len(precipitation)]
    return {"current": {"temperature_2m": 1.44, "relative_humidity_2m": 97, "pressure_msl": 1017.0, "wind_speed_10m": 0.9,
                        "rain": rain, "showers": 0, "snowfall": 0},
            "minutely_15": {"time": times, "precipitation": list(precipitation)}}


class Parse(unittest.TestCase):
    def test_values_and_units(self):
        cells = weather.parse(answer(), now=0)
        self.assertEqual((cells["OutdoorTemp"], cells["OutdoorHumidity"], cells["OutdoorWindSpeed"]), (1.4, 97, 0.9))
        self.assertEqual(cells["OutdoorPressure"], round(1017.0 * weather.HPA_TO_MMHG, 1))
        self.assertTrue(cells["WeatherOk"])
        self.assertFalse(cells["RainNow"])

    def test_precipitation_ahead(self):
        cells = weather.parse(answer(), now=0)
        self.assertEqual((cells["PrecipStart"], cells["PrecipEnd"]), ("22:30 03/11/2026", "23:15 03/11/2026"))

    def test_precipitation_now_gives_only_end(self):
        cells = weather.parse(answer(rain=0.4, precipitation=(0.4, 0.2, 0, 0)), now=0)
        self.assertTrue(cells["RainNow"])
        self.assertEqual((cells["PrecipStart"], cells["PrecipEnd"]), ("-", "22:30 03/11/2026"))

    def test_dry_day(self):
        cells = weather.parse(answer(precipitation=(0, 0, 0)), now=0)
        self.assertEqual((cells["PrecipStart"], cells["PrecipEnd"]), ("-", "-"))

    def test_precipitation_text_by_code(self):
        data = answer()
        data["current"]["weather_code"] = 71
        self.assertEqual(weather.parse(data, now=0)["PrecipNow"], "Идёт небольшой снег")
        data["current"]["weather_code"] = 3
        self.assertEqual(weather.parse(data, now=0)["PrecipNow"], "нет")

    def test_precipitation_text_without_code(self):
        self.assertEqual(weather.parse(answer(rain=0.4), now=0)["PrecipNow"], "Идёт дождь")
        data = answer()
        data["current"]["snowfall"] = 0.2
        self.assertEqual(weather.parse(data, now=0)["PrecipNow"], "Идёт снег")
        self.assertEqual(weather.parse(answer(), now=0)["PrecipNow"], "нет")

    def test_broken_answer(self):
        with self.assertRaises(ValueError):
            weather.parse({"error": True})

    def test_url_uses_coordinates(self):
        self.assertIn("latitude=55.751244&longitude=37.618423", weather.url(55.751244, 37.618423))


class Fetch(unittest.TestCase):
    def fake(self, results):
        calls = []

        def run(args, **_kw):
            calls.append(args)
            code, out = results[len(calls) - 1]
            return SimpleNamespace(returncode=code, stdout=out)
        return calls, run

    def test_direct_first(self):
        calls, run = self.fake([(0, "{}")])
        self.assertEqual(weather.fetch("https://x", "socks5h://p:1", run), "{}")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("-x", calls[0])

    def test_proxy_when_direct_fails(self):
        calls, run = self.fake([(28, ""), (0, "{}")])
        self.assertEqual(weather.fetch("https://x", "socks5h://p:1", run), "{}")
        self.assertEqual(calls[1][calls[1].index("-x") + 1], "socks5h://p:1")

    def test_no_proxy_no_answer(self):
        calls, run = self.fake([(28, "")])
        self.assertIsNone(weather.fetch("https://x", "", run))
        self.assertEqual(len(calls), 1)


PLACE = {**params.DEFAULTS, "WEATHER_LAT": 55.75, "WEATHER_LON": 37.62}


class Device(unittest.TestCase):
    def service(self, text):
        sent = []
        svc = weather.WeatherService(lambda t, p, r=False: sent.append((t, p, r)), lambda: dict(PLACE), lambda: "", threading.Event())
        real, weather.fetch = weather.fetch, lambda *a, **k: text
        try:
            svc.update()
        finally:
            weather.fetch = real
        return {t: p for t, p, _r in sent}

    def test_publishes_same_device_as_rule(self):
        got = self.service(json.dumps(answer()))
        base = f"/devices/{weather.DEVICE}/controls/"
        self.assertEqual(got[base + "OutdoorTemp"], "1.4")
        self.assertEqual(got[base + "WeatherOk"], "1")
        self.assertEqual(got[base + "PrecipStart"], "22:30 03/11/2026")
        self.assertEqual(json.loads(got[base + "OutdoorTemp/meta"])["units"], "deg C")
        self.assertEqual(got[f"/devices/{weather.DEVICE}/meta/name"], weather.TITLE)

    def test_no_coordinates_no_request(self):
        sent = []
        svc = weather.WeatherService(lambda t, p, r=False: sent.append(t), lambda: dict(params.DEFAULTS), lambda: "", threading.Event())
        real, weather.fetch = weather.fetch, lambda *a, **k: self.fail("без координат погода не запрашивается")
        try:
            self.assertEqual(svc.update(), {})
        finally:
            weather.fetch = real
        self.assertFalse([t for t in sent if t.endswith("/WeatherOk")])

    def test_failure_only_clears_ok(self):
        got = self.service(None)
        base = f"/devices/{weather.DEVICE}/controls/"
        self.assertEqual(got[base + "WeatherOk"], "0")
        self.assertNotIn(base + "OutdoorTemp", got)

    def test_republish_after_broker_restart(self):
        """Брокер перезапустился без retained: описание и последние значения возвращаются без нового запроса погоды."""
        sent = []
        svc = weather.WeatherService(lambda t, p, r=False: sent.append((t, p, r)), lambda: dict(PLACE), lambda: "", threading.Event())
        real = weather.fetch
        try:
            weather.fetch = lambda *a, **k: json.dumps(answer())
            svc.update()
            weather.fetch = lambda *a, **k: None
            svc.update()
            sent.clear()
            weather.fetch = lambda *a, **k: self.fail("republish не должен ходить в сеть")
            svc.republish()
        finally:
            weather.fetch = real
        got = {t: (p, r) for t, p, r in sent}
        base = f"/devices/{weather.DEVICE}/controls/"
        self.assertEqual(got[f"/devices/{weather.DEVICE}/meta/name"], (weather.TITLE, True))
        self.assertIn(base + "OutdoorTemp/meta", got)
        self.assertEqual(got[base + "OutdoorTemp"], ("1.4", True))
        self.assertEqual(got[base + "WeatherOk"], ("0", True))


if __name__ == "__main__":
    unittest.main()
