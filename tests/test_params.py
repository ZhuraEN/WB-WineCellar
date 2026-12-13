"""Параметры со страницы: значения по умолчанию, границы, применение логикой, сервисом и API."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import control, params, web  # noqa: E402
from wine_cellar import service as sv  # noqa: E402
from tests.test_service import Base  # noqa: E402
from tests.test_web import HOUR, T0, FakeLive, make_db  # noqa: E402


class Schema(unittest.TestCase):
    def test_defaults_are_the_code_constants(self):
        for key in control.TUNABLE:
            self.assertEqual(params.DEFAULTS[key], getattr(control, key), key)
            meta = params.BY_KEY[key]
            self.assertTrue(meta["min"] <= meta["default"] <= meta["max"], key)
        extra = set(params.DEFAULTS) - set(control.TUNABLE)
        self.assertTrue(all(k.startswith(("ALARM_", "UPS_", "WEATHER_")) or k == "SUMMARY_HOUR" for k in extra), extra)

    def test_clean_keeps_only_changes(self):
        self.assertEqual(params.clean({}), {})
        self.assertEqual(params.clean({"COOL_FAN_MIN": 70}), {})
        self.assertEqual(params.clean({"COOL_FAN_MIN": "85"}), {"COOL_FAN_MIN": 85.0})

    def test_clean_rejects_unsafe(self):
        for bad in ({"COOLING_MIN_OFF_SEC": 60}, {"EVAP_MIN_TEMP": 5}, {"NOPE": 1}, {"COOL_FAN_MIN": "x"}, {"COOL_FAN_MIN": float("nan")},
                    {"CRANKCASE_HEAT_ON_TEMP": 15, "CRANKCASE_HEAT_OFF_TEMP": 10}, {"ALARM_TEMP_MIN": 16},
                    {"EVAP_FAN_MIN": 50, "COOL_FAN_MIN": 40}, {"SUMMARY_HOUR": 9.5}, None):
            with self.assertRaises(ValueError, msg=bad):
                params.clean(bad)


class ControllerUsesParams(unittest.TestCase):
    def test_cooling_fan_minimum_follows_parameter(self):
        ctl = control.CellarController({"COOL_FAN_MIN": 85.0})
        inputs = control.Inputs(target_temp=12.0, temp_hyst=0.5, target_hum=70.0, hum_hyst=2.0, room_temp=12.6, room_hum=70.0, room_dew=7.0,
                                intake_temp=12.6, intake_dew=6.0, supply_temp=9.0, supply_dew=4.0, evap_temp=7.5, crankcase_temp=20.0, leak_input=True)
        res = ctl.step(inputs, 3600000)
        self.assertEqual(res.outputs.fan_speed, 85.0)
        self.assertEqual(control.CellarController().step(inputs, 3600000).outputs.fan_speed, control.COOL_FAN_MIN)


class ServiceAppliesParams(Base):
    def test_apply_changes_logic_and_alarm_limits(self):
        c = self.controller()
        self.assertTrue(c.apply_params({"COOL_FAN_MIN": 90, "ALARM_TEMP_MAX": 13}))
        self.assertEqual(c.ctl.p.COOL_FAN_MIN, 90)
        self.assertEqual(c.alarms.limit({"cell": "RoomTemp", "max": 16}, "max"), 13)
        self.assertFalse(c.apply_params({"COOL_FAN_MIN": 90, "ALARM_TEMP_MAX": 13}))  # то же самое - без повторного применения
        self.assertTrue(c.apply_params({}))
        self.assertEqual(c.ctl.p.COOL_FAN_MIN, control.COOL_FAN_MIN)

    def test_invalid_saved_params_keep_previous(self):
        c = self.controller()
        c.apply_params({"COOL_FAN_MIN": 90})
        self.assertFalse(c.apply_params({"COOLING_MIN_OFF_SEC": 10}))
        self.assertEqual(c.ctl.p.COOL_FAN_MIN, 90)
        self.assertEqual(c.ctl.p.COOLING_MIN_OFF_SEC, control.COOLING_MIN_OFF_SEC)

    def test_reader_returns_saved_params(self):
        path = os.path.join(self.dir.name, "settings.json")
        Path(path).write_text(json.dumps({"params": {"COOL_FAN_MIN": 80}, "telegram": {"enabled": True}}), encoding="utf-8")
        reader = sv.SettingsReader(path)
        self.assertEqual(reader.params(), {"COOL_FAN_MIN": 80})
        self.assertEqual(reader.telegram(), {"enabled": True})


class UnlockLogic(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.unlocks = web.Unlocks(lambda p: p == "pw", clock=lambda: self.now)

    def test_expires_unless_used(self):
        token, _ = self.unlocks.unlock("pw")
        self.now += web.UNLOCK_S - 10
        self.assertTrue(self.unlocks.valid(token))  # продлён
        self.now += web.UNLOCK_S - 10
        self.assertTrue(self.unlocks.valid(token))
        self.now += web.UNLOCK_S + 1
        self.assertFalse(self.unlocks.valid(token))

    def test_pause_after_wrong_passwords(self):
        for _ in range(web.UNLOCK_FAILS):
            self.assertEqual(self.unlocks.unlock("x")[1], "Неверный пароль")
        token, error = self.unlocks.unlock("pw")
        self.assertIsNone(token)
        self.assertIn("подождите", error)
        self.now += web.UNLOCK_PAUSE_S + 1
        self.assertIsNotNone(self.unlocks.unlock("pw")[0])

    def test_unavailable_check_denies(self):
        def broken(_p):
            raise web.WbAuthUnavailable("нет сокета")
        token, error = web.Unlocks(broken).unlock("pw")
        self.assertIsNone(token)
        self.assertIn("недоступна", error)


class WbCheck(unittest.TestCase):
    """Разговор с сервисом входа Wiren Board: администратор, вход и сразу выход."""

    def fake(self, good="secret", users=None):
        calls = []
        listed = users if users is not None else [{"login": "Оператор", "type": "operator"}, {"login": "Администратор", "type": "admin"}]

        def request(method, path, body=None, cookie=None, socket_path=None):
            calls.append((method, path, body and body.get("login"), cookie))
            if path == "/users":
                return 200, json.dumps(listed).encode(), ""
            if path == "/auth/login":
                return (200, b"{}", "id=abc123; Path=/") if body["password"] == good else (401, b"", "")
            return 200, b"", ""
        return calls, request

    def test_checks_admin_and_logs_out(self):
        calls, request = self.fake()
        real, web.wb_request = web.wb_request, request
        try:
            self.assertTrue(web.wb_check_admin("secret"))
            self.assertEqual(calls[-1], ("POST", "/auth/logout", None, "id=abc123"))
            self.assertNotIn("Оператор", [c[2] for c in calls])
            self.assertFalse(web.wb_check_admin("nope"))
            web.wb_request = self.fake(users=[{"login": "o", "type": "operator"}])[1]
            with self.assertRaises(web.WbAuthUnavailable):
                web.wb_check_admin("secret")
        finally:
            web.wb_request = real

    def test_empty_password_only_probes(self):
        calls, request = self.fake()
        real, web.wb_request = web.wb_request, request
        try:
            self.assertIsNone(web.wb_check_admin(""))
            self.assertNotIn("/auth/login", [c[1] for c in calls])  # пустым паролем не входим
            web.wb_request = self.fake(users=[])[1]
            with self.assertRaises(web.WbNoUsers):
                web.wb_check_admin("")
        finally:
            web.wb_request = real

    def test_no_users_opens_without_password(self):
        """Wiren Board без пользователей открыт всем - и «Параметры» тоже, без пароля."""
        def open_wb(password):
            raise web.WbNoUsers()
        token, error = web.Unlocks(open_wb).unlock("")
        self.assertTrue(token)
        self.assertIsNone(error)

    def test_empty_password_with_users_is_not_a_failure(self):
        unlocks = web.Unlocks(lambda p: None if not p else p == "pw")
        for _ in range(10):
            self.assertEqual(unlocks.unlock(""), (None, "Введите пароль"))
        self.assertTrue(unlocks.unlock("pw")[0])  # пустые попытки не ставят паузу

    def test_no_admin_is_named(self):
        def no_admin(password):
            raise web.WbAuthUnavailable("в Wiren Board нет пользователя-администратора")
        self.assertEqual(web.Unlocks(no_admin).unlock("x"), (None, "В Wiren Board нет пользователя-администратора"))


class ParamsApi(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        db = os.path.join(self.dir.name, "h.db")
        make_db(db, T0 + HOUR)
        self.settings = web.SettingsStore(os.path.join(self.dir.name, "settings.json"))
        self.app = web.App(FakeLive(), history_db=db, clock=lambda: T0 + HOUR,
                           links=web.LinkStore(os.path.join(self.dir.name, "links.json")), settings=self.settings, admin_check=lambda p: p == "pw")
        self.srv = web.serve(self.app, 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.cookie = None
        self.assertEqual(self.req("POST", "/api/unlock", {"password": "pw"})[0], 200)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.dir.cleanup()

    def req(self, method, path, data=None, origin=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.srv.server_address[1]}"
        if self.cookie:
            headers["Cookie"] = self.cookie
        conn.request(method, path, body=None if data is None else json.dumps(data), headers=headers)
        res = conn.getresponse()
        body = json.loads(res.read())
        if res.getheader("Set-Cookie"):
            self.cookie = res.getheader("Set-Cookie").split(";")[0]
        conn.close()
        return res.status, body

    def test_round_trip(self):
        code, got = self.req("GET", "/api/params")
        self.assertEqual(code, 200)
        self.assertEqual(got["saved"], {})
        self.assertEqual(len(got["params"]), len(params.PARAMS))
        self.assertEqual(self.req("POST", "/api/params", {"params": {"COOL_FAN_MIN": 80}})[0], 200)
        self.assertEqual(self.req("GET", "/api/params")[1]["saved"], {"COOL_FAN_MIN": 80.0})
        self.assertEqual(json.loads(Path(self.settings.path).read_text(encoding="utf-8"))["params"], {"COOL_FAN_MIN": 80.0})

    def test_setpoints_and_presence_saved_together(self):
        code, got = self.req("GET", "/api/params")
        self.assertIn("TempHysteresis", got["climate"])
        self.assertIn("threshold", got["presence"])
        presence = dict(got["presence"], threshold=45)
        self.assertEqual(self.req("POST", "/api/params", {"params": {}, "climate": {"TempHysteresis": 0.3}, "presence": presence})[0], 200)
        self.assertEqual(self.app.live.written, [("TempHysteresis", 0.3)])
        self.assertEqual(self.req("GET", "/api/params")[1]["presence"]["threshold"], 45)

    def test_nothing_applied_when_one_part_is_bad(self):
        presence = self.req("GET", "/api/params")[1]["presence"]
        code, _ = self.req("POST", "/api/params", {"params": {"COOL_FAN_MIN": 80}, "climate": {"TempHysteresis": 9}, "presence": dict(presence, threshold=45)})
        self.assertEqual(code, 400)
        got = self.req("GET", "/api/params")[1]
        self.assertEqual((got["saved"], got["presence"]["threshold"], self.app.live.written), ({}, presence["threshold"], []))

    def test_password_required(self):
        self.cookie = None
        for method, path in (("GET", "/api/params"), ("GET", "/api/settings"), ("POST", "/api/params"), ("POST", "/api/settings"), ("POST", "/api/telegram/test")):
            code, got = self.req(method, path, {} if method == "POST" else None)
            self.assertEqual((code, got.get("need_password")), (401, True), path)
        self.assertEqual(self.req("GET", "/api/state")[0], 200)  # показания пароль не требуют
        code, got = self.req("POST", "/api/unlock", {"password": "wrong"})
        self.assertEqual((code, got["error"]), (403, "Неверный пароль"))
        self.assertEqual(self.req("POST", "/api/unlock", {"password": "pw"}, origin=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/unlock", {"password": "pw"})[0], 200)
        self.assertEqual(self.req("GET", "/api/params")[0], 200)
        self.cookie = "wc_unlock=forged"
        self.assertEqual(self.req("GET", "/api/params")[0], 401)

    def test_rejects_bad_and_foreign(self):
        code, got = self.req("POST", "/api/params", {"params": {"COOLING_MIN_OFF_SEC": 10}})
        self.assertEqual(code, 400)
        self.assertIn("допустимо", got["error"])
        self.assertEqual(self.req("POST", "/api/params", {"params": {"COOL_FAN_MIN": 80}}, origin=False)[0], 403)
        self.assertEqual(self.req("GET", "/api/params")[1]["saved"], {})


if __name__ == "__main__":
    unittest.main()
