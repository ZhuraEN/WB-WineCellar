"""Обновление истории по хвосту должно давать то же, что полный подсчёт."""
import base64
import http.client
import json
import os
import random
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import web  # noqa: E402

T0 = 1_800_000_000_000
HOUR = 3_600_000


def make_db(path, until_ms):
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE channels (int_id INTEGER PRIMARY KEY, device TEXT, control TEXT);
        CREATE TABLE data (channel INTEGER, value TEXT, timestamp INTEGER);
        CREATE INDEX i ON data(channel, timestamp);""")
    names = ["RoomTemp", "RoomHum", "OutdoorUnit", "NozzlesRelay", "EvapTemp", *web.SETPOINTS]
    db.executemany("INSERT INTO channels VALUES (?,?,?)", [(i, web.CTRL, n) for i, n in enumerate(names)])
    rnd = random.Random(5)
    start = T0 - 40 * 24 * HOUR
    rows = [(names.index("TargetTemp"), "12", start), (names.index("TempHysteresis"), "0.5", start),
            (names.index("TargetHum"), "70", start), (names.index("HumHysteresis"), "2", start),
            (names.index("TargetTemp"), "12.5", T0 + 3 * HOUR)]
    t = T0
    while t < until_ms:
        rows.append((0, str(12 + rnd.random()), t))
        rows.append((1, str(60 + rnd.random() * 12), t))
        rows.append((2, "1" if (t // 600000) % 4 == 0 else "0", t))
        rows.append((4, str(rnd.random() * 10), t))
        t += 20000
    rows += [(0, "0", T0 + 5 * HOUR), (0, "6.1", T0 + 5 * HOUR + 20000)]
    db.executemany("INSERT INTO data VALUES (?,?,?)", rows)
    db.commit()
    db.close()


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = os.path.join(self.dir.name, "h.db")
        self.end = T0 + 30 * HOUR
        make_db(self.path, self.end)

    def tearDown(self):
        self.dir.cleanup()

    def test_incremental_equals_full(self):
        for name in web.RANGES:
            inc = web.HistoryCache(name, self.path)
            for step in range(8):
                inc._refresh(self.end - (8 - step) * HOUR + 1234)
            got = inc._refresh(self.end)
            full = web.HistoryCache(name, self.path)._refresh(self.end)
            self.assertEqual(got["series"], full["series"], name)
            self.assertEqual(got["summary"], full["summary"], name)

    def test_glitch_is_excluded(self):
        res = web.HistoryCache("24h", self.path)._refresh(T0 + 6 * HOUR)
        self.assertGreaterEqual(res["summary"]["temp"]["min"], 12)

    def test_starts_counted(self):
        res = web.HistoryCache("6h", self.path)._refresh(T0 + 4 * HOUR)
        self.assertEqual(res["summary"]["compressor_starts"], 6)


class PanTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = os.path.join(self.dir.name, "h.db")
        self.end = T0 + 40 * HOUR
        make_db(self.path, self.end)

    def tearDown(self):
        self.dir.cleanup()

    def test_window_equals_query_at_that_moment(self):
        at = T0 + 20 * HOUR
        for name in ("1h", "6h", "24h"):
            cache = web.HistoryCache(name, self.path, lambda: self.end)
            aligned = at - at % cache.bucket_ms
            got = cache.window(at)
            want = web.HistoryCache(name, self.path, lambda: aligned, keep_ms=cache.span_ms)._refresh(aligned)
            self.assertEqual(got["until"], aligned, name)
            self.assertEqual(got["series"], want["series"], name)
            self.assertEqual(got["summary"], want["summary"], name)

    def test_week_uses_kept_buckets(self):
        at = T0 + 20 * HOUR
        cache = web.HistoryCache("7d", self.path, lambda: self.end)
        cache.get()
        got = cache.window(at)
        aligned = at - at % cache.bucket_ms
        self.assertEqual(got["until"], aligned)
        self.assertTrue(all(r[0] <= aligned for r in got["series"]["RoomTemp"]))
        self.assertLess(got["series"]["RoomTemp"][-1][0], self.end)
        self.assertGreater(len(got["series"]["RoomTemp"]), 0)
        self.assertEqual(got["summary"]["temp"]["avg"], web.HistoryCache("7d", self.path, lambda: aligned, keep_ms=cache.span_ms)._refresh(aligned)["summary"]["temp"]["avg"])

    def test_week_window_keeps_visits(self):
        """Посещение в сдвинутой неделе должно быть таким же, как при прямом запросе на тот момент."""
        db = sqlite3.connect(self.path)
        motion = db.execute("SELECT int_id FROM channels WHERE control='RoomMotion'").fetchone()
        if motion is None:
            db.execute("INSERT INTO channels VALUES (99,?,'RoomMotion')", (web.CTRL,))
            motion = (99,)
        now = T0 + 20 * 24 * HOUR
        visit = now - 15 * 24 * HOUR
        recent = now - HOUR
        db.executemany("INSERT INTO data VALUES (?,?,?)", [(motion[0], "300", visit), (motion[0], "300", recent)])
        db.commit()
        db.close()
        cache = web.HistoryCache("7d", self.path, lambda: now)
        live = cache.get()
        self.assertEqual(live["presence"], [[recent, recent]])
        shifted = cache.window(visit + 24 * HOUR)
        self.assertEqual(shifted["presence"], [[visit, visit]])
        month = web.HistoryCache("30d", self.path, lambda: now).get()
        self.assertEqual(month["presence"], [[visit, visit], [recent, recent]])

    def test_week_air_uses_fine_buckets_without_starting_early(self):
        db = sqlite3.connect(self.path)
        db.execute("INSERT INTO channels VALUES (98,?,'RoomCO2')", (web.CTRL,))
        now = T0 + 20 * 24 * HOUR
        step = 1800000
        start = now - now % step - 10 * HOUR
        rise = start + 5 * HOUR + 600000
        rows = [(98, "430" if t < rise else "1000", t) for t in range(start, start + 10 * HOUR, 60000)]
        db.executemany("INSERT INTO data VALUES (?,?,?)", rows)
        db.commit()
        db.close()
        cache = web.HistoryCache("7d", self.path, lambda: now)
        got = cache.get()
        self.assertEqual(got["series_bucket"]["RoomCO2"], step)
        co2 = got["series"]["RoomCO2"]
        self.assertTrue(all(r[0] % step == 0 for r in co2))
        grown = [r for r in co2 if r[1] > 431]
        self.assertGreaterEqual(grown[0][0], rise - rise % step)
        self.assertLess(grown[0][0] + step / 2, rise + step)
        self.assertTrue(all(r[0] % cache.bucket_ms == 0 for r in got["series"]["RoomTemp"]))
        # Обновление по хвосту даёт те же точные интервалы, что и полный подсчёт.
        fresh = web.HistoryCache("7d", self.path, lambda: now)
        fresh._refresh(now - 3 * HOUR)
        self.assertEqual(fresh._refresh(now)["series"]["RoomCO2"], web.HistoryCache("7d", self.path, lambda: now)._refresh(now)["series"]["RoomCO2"])

    def test_visitor_does_not_wait_for_refresh(self):
        cache = web.HistoryCache("1h", self.path, lambda: self.end)
        first = cache.get()
        started, release = threading.Event(), threading.Event()
        real = cache._refresh

        def slow(now_ms):
            started.set()
            release.wait(10)
            return real(now_ms)
        cache._refresh = slow
        cache.result_at = 0
        self.assertIs(cache.get(), first)
        self.assertTrue(started.wait(5))
        self.assertIs(cache.get(), first)  # пересчёт ещё идёт, второй не запускается
        release.set()
        for _ in range(200):
            if not cache.refreshing:
                break
            time.sleep(0.02)
        self.assertFalse(cache.refreshing)
        self.assertIsNot(cache.get(), first)

    def test_depth_is_limited_and_future_returns_live(self):
        cache = web.HistoryCache("6h", self.path, lambda: self.end)
        far = cache.window(self.end - 90 * 24 * HOUR)
        self.assertGreaterEqual(far["since"], self.end - web.PAN_DEPTH_MS - cache.bucket_ms)
        self.assertEqual(cache.window(self.end + HOUR)["until"], self.end)

    def test_window_sees_presence_setting(self):
        cache = web.HistoryCache("1h", self.path, lambda: self.end)
        cache.window(T0 + HOUR)
        self.assertEqual(len(cache.windows), 1)
        cache.invalidate()
        self.assertEqual(len(cache.windows), 0)


class PresenceTest(unittest.TestCase):
    def test_spans_merge_and_ignore_background(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE data (channel INTEGER, value TEXT, timestamp INTEGER)")
        minute = 60000
        rows = [(9, 11, 0), (9, 15, minute), (9, 300, 10 * minute), (9, 12, 11 * minute), (9, 500, 18 * minute), (9, 40, 60 * minute), (8, 900, 30 * minute)]
        db.executemany("INSERT INTO data (channel,value,timestamp) VALUES (?,?,?)", [(c, str(v), t) for c, v, t in rows])
        self.assertEqual(web.presence_spans(db, 9, 0, 100 * minute, merge_s=600), [[10 * minute, 18 * minute], [60 * minute, 60 * minute]])
        self.assertEqual(web.presence_spans(db, 9, 0, 100 * minute), [[10 * minute, 10 * minute], [18 * minute, 18 * minute], [60 * minute, 60 * minute]])


class PresenceSourcesTest(unittest.TestCase):
    def test_sources_form_one_period_from_first_to_last_event(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE data (channel INTEGER, value TEXT, timestamp INTEGER)")
        minute = 60000
        # Шум начинает, движение продолжает, снова шум заканчивает; паузы внутри меньше объединения.
        rows = [(2, 70, 10 * minute), (1, 300, 12 * minute), (1, 300, 14 * minute), (2, 70, 16 * minute), (1, 300, 30 * minute)]
        db.executemany("INSERT INTO data (channel,value,timestamp) VALUES (?,?,?)", [(c, str(v), t) for c, v, t in rows])
        self.assertEqual(web.presence_spans(db, 1, 0, 60 * minute, 25, 180, [(2, 55)]), [[10 * minute, 16 * minute], [30 * minute, 30 * minute]])

    def test_other_sources_never_start_a_visit(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE data (channel INTEGER, value TEXT, timestamp INTEGER)")
        minute = 60000
        rows = [(1, 12, 0), (1, 300, 100 * minute), (2, 70, 101 * minute), (2, 40, 200 * minute), (2, 70, 300 * minute), (3, 5, 400 * minute), (3, 1, 500 * minute)]
        db.executemany("INSERT INTO data (channel,value,timestamp) VALUES (?,?,?)", [(c, str(v), t) for c, v, t in rows])
        motion = [[100 * minute, 100 * minute]]
        self.assertEqual(web.presence_spans(db, 1, 0, 600 * minute, 30, 0), motion)
        # Шум рядом с движением расширяет посещение, шум и свет отдельно от движения не считаются.
        self.assertEqual(web.presence_spans(db, 1, 0, 600 * minute, 30, 90, [(2, 58)]), [[100 * minute, 101 * minute]])
        self.assertEqual(web.presence_spans(db, 1, 0, 600 * minute, 30, 90, [(2, 58), (3, 2)]), [[100 * minute, 101 * minute]])
        self.assertEqual(web.presence_spans(db, 9, 0, 600 * minute, 30, 90, [(2, 58), (3, 2)]), [])
        # Выключенный источник (нет в extra) и порог выше значения не влияют.
        self.assertEqual(web.presence_spans(db, 1, 0, 600 * minute, 30, 90, [(2, 80)]), motion)


class FakeLive:
    driver = None

    def __init__(self):
        self.written = []

    def snapshot(self):
        return {"connected": True, "age_s": 1, "values": {"RoomTemp": "12.3", "TargetTemp": "12.0", "TempHysteresis": "0.5", "TargetHum": "70", "HumHysteresis": "2", "SystemEnabled": "1"}}

    def publish_setting(self, name, value):
        self.written.append((name, value))


class SystemStatsTest(unittest.TestCase):
    def test_reads_proc_and_sys(self):
        with tempfile.TemporaryDirectory() as d:
            proc, sysd = os.path.join(d, "proc"), os.path.join(d, "sys")
            os.makedirs(proc)
            for i, (kind, temp) in enumerate((("gpu-thermal", 61000), ("cpu-thermal", 55709))):
                zone = os.path.join(sysd, "class", "thermal", f"thermal_zone{i}")
                os.makedirs(zone)
                Path(zone, "type").write_text(kind + "\n")
                Path(zone, "temp").write_text(f"{temp}\n")
            hw = os.path.join(sysd, "class", "hwmon", "hwmon2")
            os.makedirs(hw)
            Path(hw, "name").write_text("iio_hwmon_pcb_temp\n")
            Path(hw, "temp1_input").write_text("47370\n")
            Path(proc, "meminfo").write_text("MemTotal: 4000 kB\nMemFree: 100 kB\nMemAvailable: 3000 kB\n")
            stats = web.SystemStats(proc, sysd)
            Path(proc, "stat").write_text("cpu  100 0 100 700 100 0 0 0 0 0\n")
            first = stats.snapshot()
            self.assertIsNone(first["cpu"])  # первый замер - без разницы
            Path(proc, "stat").write_text("cpu  150 0 150 750 100 0 0 0 0 0\n")
            got = stats.snapshot()
            self.assertEqual(got["cpu"], 66.7)
            self.assertEqual(got["memory"], 25.0)
            self.assertEqual(got["cpu_temp"], 55.7)
            self.assertEqual(got["board_temp"], 47.4)
            self.assertNotIn("lan", got)

    def test_missing_files_give_none(self):
        got = web.SystemStats("/nonexistent", "/nonexistent").snapshot()
        self.assertEqual((got["cpu"], got["memory"], got["cpu_temp"], got["board_temp"]), (None, None, None, None))


class LinksTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        path = os.path.join(self.dir.name, "h.db")
        make_db(path, T0 + HOUR)
        self.links = web.LinkStore(os.path.join(self.dir.name, "links.json"))
        self.app = web.App(FakeLive(), history_db=path, clock=lambda: T0 + HOUR, links=self.links, settings=web.SettingsStore(os.path.join(self.dir.name, "settings.json")),
                           admin_check=lambda password: password == "pw")
        self.admin = web.serve(self.app, 0)
        self.view = web.serve(self.app, 0, web.ViewHandler)
        for srv in (self.admin, self.view):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.cookie = None
        code, _ = self.req(self.admin, "/api/unlock", "POST", json.dumps({"password": "pw"}), self.origin(self.admin))
        self.assertEqual(code, 200)

    def tearDown(self):
        for srv in (self.admin, self.view):
            srv.shutdown()
            srv.server_close()
        self.dir.cleanup()

    def req(self, srv, path, method="GET", body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        headers = dict(headers or {})
        if srv is self.admin and self.cookie:
            headers["Cookie"] = self.cookie
        conn.request(method, path, body=body, headers=headers)
        res = conn.getresponse()
        data = res.read()
        if res.getheader("Set-Cookie"):
            self.cookie = res.getheader("Set-Cookie").split(";")[0]
        conn.close()
        return res.status, data

    def origin(self, srv):
        return {"Origin": f"http://127.0.0.1:{srv.server_address[1]}", "Content-Type": "application/json"}

    def test_view_with_token(self):
        token, _ = self.links.create("гость", 30)
        code, html = self.req(self.view, f"/v/{token}/")
        self.assertEqual(code, 200)
        self.assertIn(b'data-view="1"', html)
        code, state = self.req(self.view, f"/v/{token}/api/state")
        self.assertEqual(code, 200)
        self.assertNotIn("shadow", json.loads(state))
        self.assertEqual(self.req(self.view, f"/v/{token}/api/history?range=6h")[0], 200)

    def test_view_rejects(self):
        token, link = self.links.create("гость", 30)
        for path in ["/", "/api/state", "/api/settings", "/v/", "/v/wrong/", "/v/wrong/api/state", f"/v/{token}/api/settings", f"/v/{token}/../../api/settings"]:
            self.assertEqual(self.req(self.view, path)[0], 404, path)
        for method in ("POST", "DELETE", "PUT"):
            self.assertNotEqual(self.req(self.view, f"/v/{token}/api/links", method)[0], 200, method)
        self.assertTrue(self.links.revoke(link["id"]))
        self.assertEqual(self.req(self.view, f"/v/{token}/")[0], 404)

    def test_expired(self):
        token, _ = self.links.create("гость", 1, now_ms=1000)
        self.assertEqual(self.req(self.view, f"/v/{token}/")[0], 404)

    def test_token_not_stored_and_survives_restart(self):
        token, _ = self.links.create("гость", 0)
        raw = Path(self.links.path).read_text(encoding="utf-8")
        self.assertNotIn(token, raw)
        self.assertTrue(web.LinkStore(self.links.path).check(token))

    def test_corrupt_file_denies(self):
        Path(self.links.path).write_text("{oops", encoding="utf-8")
        self.assertEqual(web.LinkStore(self.links.path).listing(), [])

    def post(self, path, data, headers=None):
        return self.req(self.admin, path, "POST", json.dumps(data), self.origin(self.admin) if headers is None else headers)

    def test_save_creates_and_revokes_links(self):
        self.assertEqual(self.post("/api/settings", {}, {})[0], 403)
        self.assertEqual(self.post("/api/settings", {}, {"Origin": "http://evil.example"})[0], 403)
        code, data = self.post("/api/settings", {"links": {"create": [{"name": "гость", "days": 7}]}})
        self.assertEqual(code, 200)
        token = json.loads(data)["created"][0]["token"]
        self.assertEqual(self.req(self.view, f"/v/{token}/")[0], 200)
        listed = json.loads(self.req(self.admin, "/api/settings")[1])["links"]
        self.assertEqual(len(listed), 1)
        self.assertNotIn("hash", listed[0])
        self.assertEqual(self.post("/api/settings", {"links": {"revoke": [listed[0]["id"]]}})[0], 200)
        self.assertEqual(self.req(self.view, f"/v/{token}/")[0], 404)

    def test_telegram_secrets_never_returned(self):
        token = "123456:" + "A" * 30
        form = {"enabled": True, "label": "Погреб", "chat_ids": "-100, 5", "token": token, "proxy": "socks5h://user:secret@proxy.example:1080"}
        self.assertEqual(self.post("/api/settings", {"telegram": form})[0], 200)
        code, raw = self.req(self.admin, "/api/settings")
        self.assertNotIn(token.encode(), raw)
        self.assertNotIn(b"secret", raw)
        tg = json.loads(raw)["telegram"]
        self.assertEqual((tg["token_set"], tg["proxy_host"], tg["chat_ids"]), (True, "proxy.example:1080", "-100,5"))
        self.assertEqual(oct(os.stat(self.app.settings.path).st_mode)[-3:], "600" if os.name != "nt" else oct(os.stat(self.app.settings.path).st_mode)[-3:])
        self.assertEqual(self.post("/api/settings", {"telegram": {"enabled": False, "label": "", "chat_ids": ""}})[0], 200)
        kept = self.app.settings.telegram()
        self.assertEqual((kept["token"], kept["proxy"], kept["enabled"]), (token, form["proxy"], False))
        self.assertEqual(self.post("/api/settings", {"telegram": {"clear_proxy": True}})[0], 200)
        self.assertEqual(self.app.settings.telegram()["proxy"], "")

    def test_bad_form_changes_nothing(self):
        before = self.links.listing()
        bad = [{"telegram": {"token": "плохой"}, "links": {"create": [{"name": "гость"}]}},
               {"telegram": {"chat_ids": "abc"}}, {"telegram": {"proxy": "ftp://x"}},
               {"telegram": {"label": "ok"}, "links": {"create": [{"name": " "}]}}]
        for form in bad:
            self.assertEqual(self.post("/api/settings", form)[0], 400, form)
        self.assertEqual(self.links.listing(), before)
        self.assertEqual(self.app.settings.telegram(), {})

    def test_telegram_test_uses_form_without_saving(self):
        sent = []
        self.app.telegram_sender = lambda cfg, text: sent.append((cfg, text))
        code, data = self.post("/api/telegram/test", {"token": "1:" + "B" * 30, "chat_ids": "7"})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(data)["ok"])
        self.assertEqual(sent[0][0]["chat_ids"], "7")
        self.assertEqual(self.app.settings.telegram(), {})

    def test_background_saved_served_removed(self):
        jpeg = b"\xff\xd8\xff\xe0" + b"x" * 100
        data = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
        self.assertEqual(self.req(self.admin, "/background.jpg")[0], 404)
        self.assertEqual(self.post("/api/settings", {"appearance": {"background": data, "blur_on": True, "blur": 20}})[0], 200)
        self.assertEqual(self.req(self.admin, "/background.jpg")[1], jpeg)
        token, _ = self.links.create("гость", 30)
        self.assertEqual(self.req(self.view, f"/v/{token}/background.jpg")[1], jpeg)
        self.assertEqual(self.req(self.view, "/background.jpg")[0], 404)
        look = json.loads(self.req(self.view, f"/v/{token}/api/state")[1])["appearance"]
        self.assertEqual((look["has_background"], look["blur_on"], look["blur"], look["version"]), (True, True, 20, 1))
        self.assertEqual(self.post("/api/settings", {"appearance": {"background": "keep", "blur_on": False, "blur": 5}})[0], 200)
        look = json.loads(self.req(self.admin, "/api/state")[1])["appearance"]
        self.assertEqual((look["has_background"], look["blur_on"], look["version"]), (True, False, 1))
        self.assertEqual(self.post("/api/settings", {"appearance": {"background": "remove", "blur_on": False, "blur": 5}})[0], 200)
        self.assertEqual(self.req(self.admin, "/background.jpg")[0], 404)
        self.assertFalse(json.loads(self.req(self.admin, "/api/state")[1])["appearance"]["has_background"])

    def test_title_saved_shown_to_guest_and_reset(self):
        token, _ = self.links.create("гость", 30)
        title = lambda srv, path: json.loads(self.req(srv, path)[1])["appearance"]["title"]
        self.assertEqual(title(self.admin, "/api/state"), web.DEFAULT_TITLE)
        look = {"background": "keep", "blur_on": False, "blur": 5}
        self.assertEqual(self.post("/api/settings", {"appearance": {**look, "title": "  Погреб   на даче <b> "}})[0], 200)
        self.assertEqual(title(self.view, f"/v/{token}/api/state"), "Погреб на даче <b>")
        self.assertEqual(self.post("/api/settings", {"appearance": look})[0], 200)
        self.assertEqual(title(self.admin, "/api/state"), "Погреб на даче <b>")
        self.assertEqual(self.post("/api/settings", {"appearance": {**look, "title": "x" * 61}})[0], 400)
        self.assertEqual(self.post("/api/settings", {"appearance": {**look, "title": " "}})[0], 200)
        self.assertEqual(title(self.admin, "/api/state"), web.DEFAULT_TITLE)

    def test_bad_background_rejected(self):
        bad = ["data:text/html;base64,PGI+", "data:image/jpeg;base64,PGI+", "data:image/jpeg;base64,@@@", 5]
        for value in bad:
            self.assertEqual(self.post("/api/settings", {"appearance": {"background": value}})[0], 400, value)
        self.assertEqual(self.post("/api/settings", {"appearance": {"background": "keep", "blur": 999}})[0], 400)
        self.assertEqual(self.req(self.admin, "/background.jpg")[0], 404)

    def test_chart_smoothing_saved_and_checked(self):
        look = self.app.settings.appearance()
        self.assertEqual((look["smooth_on"], look["smooth"]), (True, 5))
        self.assertEqual(self.post("/api/settings", {"appearance": {"background": "keep", "smooth_on": False, "smooth": 8}})[0], 200)
        look = self.app.settings.appearance()
        self.assertEqual((look["smooth_on"], look["smooth"]), (False, 8))
        for bad in (0, 11):
            self.assertEqual(self.post("/api/settings", {"appearance": {"background": "keep", "smooth": bad}})[0], 400, bad)

    def test_climate_written_only_when_changed_and_valid(self):
        live = self.app.live
        self.assertEqual(self.post("/api/settings", {"climate": {"TargetTemp": 12.0, "SystemEnabled": True}})[0], 200)
        self.assertEqual(live.written, [])
        self.assertEqual(self.post("/api/settings", {"climate": {"TargetTemp": 13.0, "SystemEnabled": False}})[0], 200)
        self.assertEqual(live.written, [("TargetTemp", 13.0), ("SystemEnabled", False)])
        live.written.clear()
        for bad in ({"TargetTemp": 40}, {"TargetHum": 10}, {"HumHysteresis": "x"}, {"TempHysteresis": 0}):
            self.assertEqual(self.post("/api/settings", {"climate": bad, "links": {"create": [{"name": "g"}]}})[0], 400, bad)
        self.assertEqual(live.written, [])
        self.assertEqual(self.links.listing(), [])

    def test_climate_limits_match_controller(self):
        from wine_cellar import service
        for name, (low, high) in web.CLIMATE_LIMITS.items():
            self.assertEqual((service.SETTINGS[name]["min"], service.SETTINGS[name]["max"]), (low, high))

    def test_presence_threshold_changes_spans_immediately(self):
        path = os.path.join(self.dir.name, "m.db")
        db = sqlite3.connect(path)
        db.executescript("""CREATE TABLE channels (int_id INTEGER PRIMARY KEY, device TEXT, control TEXT);
            CREATE TABLE data (channel INTEGER, value TEXT, timestamp INTEGER);""")
        db.execute("INSERT INTO channels VALUES (1,?,'RoomMotion')", (web.CTRL,))
        db.executemany("INSERT INTO data VALUES (1,?,?)", [("40", T0 + HOUR - 100000), ("11", T0 + HOUR - 50000)])
        db.commit()
        db.close()
        for cache in self.app.caches.values():
            cache.db_path = path
        spans = lambda: json.loads(self.req(self.admin, "/api/history?range=3h")[1])["presence"]
        self.assertEqual(json.loads(self.req(self.admin, "/api/settings")[1])["presence"]["threshold"], 30)
        self.assertEqual(len(spans()), 1)
        self.assertEqual(self.post("/api/settings", {"presence": {"threshold": 50}})[0], 200)
        self.assertEqual(spans(), [])
        self.assertEqual(web.SettingsStore(self.app.settings.path).presence()["threshold"], 50)
        for bad in (0, 9999, "x"):
            self.assertEqual(self.post("/api/settings", {"presence": {"threshold": bad}})[0], 400, bad)
        self.assertEqual(self.app.settings.presence()["threshold"], 50)

    def test_presence_sources_default_off_and_saved(self):
        got = json.loads(self.req(self.admin, "/api/settings")[1])["presence"]
        self.assertEqual((got["use_light"], got["use_sound"], got["sound_threshold"], got["light_threshold"]), (False, False, 58.0, 2.0))
        self.assertEqual(self.post("/api/settings", {"presence": {"use_sound": True, "sound_threshold": 60}})[0], 200)
        kept = web.SettingsStore(self.app.settings.path).presence()
        self.assertEqual((kept["use_sound"], kept["sound_threshold"], kept["use_light"]), (True, 60, False))
        for bad in ({"sound_threshold": 5}, {"light_threshold": 0}, {"sound_threshold": "x"}):
            self.assertEqual(self.post("/api/settings", {"presence": bad})[0], 400, bad)
        self.assertEqual(self.app.settings.presence()["sound_threshold"], 60)

    def test_presence_merge_setting(self):
        self.assertEqual(json.loads(self.req(self.admin, "/api/settings")[1])["presence"]["merge_s"], 60)
        self.assertEqual(self.post("/api/settings", {"presence": {"merge_s": 300}})[0], 200)
        self.assertEqual((self.app.settings.presence()["threshold"], self.app.settings.presence()["merge_s"]), (30, 300))
        for bad in (-1, 9999, "x"):
            self.assertEqual(self.post("/api/settings", {"presence": {"merge_s": bad}})[0], 400, bad)
        self.assertEqual(web.SettingsStore(self.app.settings.path).presence()["merge_s"], 300)

    def test_write_failure_returns_error(self):
        real = web.os.replace

        def denied(_a, _b):
            raise PermissionError("занято")
        web.os.replace = denied
        try:
            code, data = self.post("/api/settings", {"presence": {"threshold": 44}})
        finally:
            web.os.replace = real
        self.assertEqual(code, 500)
        self.assertIn("error", json.loads(data))

    def test_transient_lock_is_retried(self):
        real, calls = web.os.replace, []

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("занято")
            real(a, b)
        web.os.replace = flaky
        try:
            self.assertEqual(self.post("/api/settings", {"presence": {"threshold": 44}})[0], 200)
        finally:
            web.os.replace = real
        self.assertEqual(len(calls), 3)
        self.assertEqual(web.SettingsStore(self.app.settings.path).presence()["threshold"], 44)

    def test_history_end_parameter(self):
        token, _ = self.links.create("гость", 30)
        at = T0 + HOUR // 2
        self.assertEqual(self.req(self.admin, f"/api/history?range=1h&end={at}")[0], 200)
        self.assertEqual(self.req(self.view, f"/v/{token}/api/history?range=1h&end={at}")[0], 200)
        self.assertEqual(self.req(self.admin, f"/api/history?range=30d&end={at}")[0], 400)
        self.assertEqual(self.req(self.admin, "/api/history?range=1h&end=abc")[0], 400)

    def test_view_cannot_change_climate(self):
        token, _ = self.links.create("гость", 30)
        self.assertEqual(self.req(self.view, f"/v/{token}/api/settings", "POST", "{}", self.origin(self.view))[0], 405)
        self.assertEqual(self.app.live.written, [])

    def test_view_has_no_settings(self):
        token, _ = self.links.create("гость", 30)
        self.assertEqual(self.req(self.view, f"/v/{token}/api/settings")[0], 404)
        self.assertEqual(self.req(self.view, "/api/settings")[0], 404)
        self.assertNotEqual(self.req(self.view, f"/v/{token}/api/telegram/test", "POST", "{}")[0], 200)


if __name__ == "__main__":
    unittest.main()


class Credit(unittest.TestCase):
    def test_default_and_own_credit(self):
        self.assertIn(b"SmartHouseGuide", web.page())
        with tempfile.TemporaryDirectory() as d:
            own = os.path.join(d, "credit.html")
            with open(own, "w", encoding="utf-8") as f:
                f.write('<div class="card credit"><span>Своя подпись</span></div>\n')
            html = web.page(view=True, credit_file=own).decode()
        self.assertIn("Своя подпись", html)
        self.assertNotIn("SmartHouseGuide", html)
        self.assertIn('data-view="1"', html)
        self.assertEqual(html.count('class="card credit"'), 1)
