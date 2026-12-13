"""Страница интеграции: текущее состояние и графики из истории Wiren Board.

Сервис отдельный от управления: его падение не должно влиять на климат. Слушает только 127.0.0.1.
Два порта: основной за gate с авторизацией Wiren Board и порт ссылок на просмотр за gate без неё.
На втором порту есть только чтение показаний и только по действующей ссылке. В MQTT сервис пишет
только уставки, через /on и только по кнопке «Сохранить» на основном порту.
"""
import base64
import binascii
import hashlib
import hmac
import json
import secrets
import logging
import os
import re
import subprocess
import signal
import sqlite3
import threading
import time
import http.client
import socket
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import data_file
from . import devices as roles
from . import params as tunables

log = logging.getLogger("wb-winecellar-web")

PORT = int(os.environ.get("WINE_CELLAR_WEB_PORT", "7099"))
HISTORY_DB = os.environ.get("WINE_CELLAR_HISTORY_DB", "/var/lib/wirenboard/db/data.db")
VIEW_PORT = int(os.environ.get("WINE_CELLAR_VIEW_PORT", "7100"))
LINKS_FILE = data_file("links.json", "WINE_CELLAR_LINKS")
SETTINGS_FILE = data_file("settings.json", "WINE_CELLAR_SETTINGS")
# Свой блок подписи внизу страницы вместо стандартного: целиком <div class="card credit">…</div>.
CREDIT_FILE = data_file("credit.html", "WINE_CELLAR_CREDIT")
MQTT_HOST = os.environ.get("WINE_CELLAR_MQTT_HOST", "127.0.0.1")
CTRL = "wine_cellar"
UI_FILE = Path(__file__).with_name("ui.html")


def page(view=False, credit_file=None):
    """Страница; подпись внизу заменяется своей из CREDIT_FILE, если он есть."""
    html = UI_FILE.read_text(encoding="utf-8")
    try:
        credit = Path(credit_file or CREDIT_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        credit = ""
    if credit:
        start, end = html.find("<!--credit-->"), html.find("<!--/credit-->")
        if 0 <= start < end:
            html = html[:start] + credit + html[end + len("<!--/credit-->"):]
    if view:
        html = html.replace('<html lang="ru">', '<html lang="ru" data-view="1">', 1)
    return html.encode()

RANGES = {"1h": (3600, 20), "3h": (3 * 3600, 30), "6h": (6 * 3600, 60), "24h": (86400, 300), "7d": (7 * 86400, 7200), "30d": (30 * 86400, 21600)}
SERIES = ["RoomTemp", "RoomHum", "SupplyTemp", "IntakeTemp", "EvapTemp", "OutdoorTemp", "RoomCO2", "RoomVOC",
          "OutdoorUnit", "ValveRelay", "FanRelay", "NozzlesRelay", "HeaterRelay", "ExhaustRelay", "Crankcase"]
# Датчик без данных раньше записывался нулём, в графиках это не показания.
POSITIVE_ONLY = {"RoomTemp", "RoomHum", "SupplyTemp", "IntakeTemp", "RoomCO2"}
SENSOR_SERIES = POSITIVE_ONLY | {"EvapTemp", "RoomVOC"}
GLITCH_MARGIN_MS = 180000
MAX_GLITCH_SPANS = 200
SETPOINTS = ["TargetTemp", "TempHysteresis", "TargetHum", "HumHysteresis"]
# Датчик движения в пустом погребе показывает 8-15 (99 % записей за месяц), человек даёт сотни.
PRESENCE_CONTROL = "RoomMotion"
PRESENCE_THRESHOLD = 30.0  # по умолчанию, меняется в настройках
PRESENCE_LIMITS = (1, 5000)
PRESENCE_MERGE_S = 60  # по умолчанию: движения с такой паузой считаем одним посещением
PRESENCE_MERGE_LIMITS = (0, 3600)
# Дополнительные источники присутствия. Пороги по умолчанию подобраны по истории за месяц:
# шум работающего вентилятора доходит до 51 дБ. Сами по себе они посещение не создают, см. presence_spans.
PRESENCE_EXTRA = {
    "light": {"control": "RoomIlluminance", "default": 2.0, "limits": (0.1, 100000), "name": "освещённости"},
    "sound": {"control": "RoomSound", "default": 58.0, "limits": (20, 130), "name": "шума"},
}
BAND_KEYS = [("temp", "RoomTemp", "TargetTemp", "TempHysteresis"), ("hum", "RoomHum", "TargetHum", "HumHysteresis")]
BANDS = [k[1:] for k in BAND_KEYS]
# Настройки климата: те же границы, что у контроллера.
CLIMATE_LIMITS = {"TargetTemp": (10, 16), "TempHysteresis": (0.1, 3.0), "TargetHum": (60, 80), "HumHysteresis": (1.0, 15.0)}
CONTROL_DRIVER = "wb-winecellar"
MAX_BODY = 16384
REPLACE_ATTEMPTS = 5
MAX_BACKGROUND_BYTES = 6 * 1024 * 1024
MAX_SETTINGS_BODY = MAX_BACKGROUND_BYTES * 4 // 3 + MAX_BODY
BLUR_MAX = 40
DEFAULT_BLUR = 12
SMOOTH_MAX = 10
DEFAULT_SMOOTH = 5  # обычная степень сглаживания графиков
DEFAULT_TITLE = "Винный погреб"
TITLE_MAX = 60
TELEGRAM_TIMEOUT_S = 15
MAX_LINKS = 100
LINK_SEEN_SAVE_S = 600
# Глубина просмотра истории: дальше месяца график не сдвигается.
PAN_DEPTH_MS = 30 * 86400000
# Воздух меняется резко и редко: на неделе двухчасовое среднее показывало бы рост раньше, чем он начался.
FINE_BUCKETS = {"7d": {"RoomCO2": 1800000, "RoomVOC": 1800000}}
# Погода обновляется раз в 10 минут: на коротких периодах её интервал не мельче 15 минут, иначе линия рвётся.
MIN_BUCKETS = {"OutdoorTemp": 900000}
# Ряды не с устройства контроллера: имя ряда -> устройство.
OTHER_SERIES = {"OutdoorTemp": "wine_cellar_weather"}
FIXED_RANGE = "30d"  # месяц показывает всю глубину, сдвигать его некуда
WINDOW_CACHE = 24
CACHE_S = {"1h": 15, "3h": 30, "6h": 30, "24h": 30, "7d": 300, "30d": 900}  # длинные периоды считаются дольше и меняются медленно


def connect_ro(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    db.execute("PRAGMA query_only=1")
    return db


def channel_ids(db, names):
    marks = ",".join("?" * len(names))
    rows = db.execute(f"SELECT control,int_id FROM channels WHERE device=? AND control IN ({marks})", [CTRL, *names])
    ids = dict(rows.fetchall())
    for name in names:
        if name in OTHER_SERIES:
            row = db.execute("SELECT int_id FROM channels WHERE device=? AND control=?", (OTHER_SERIES[name], name)).fetchone()
            if row:
                ids[name] = row[0]
    return ids


def step_series(db, channel, since_ms, until_ms):
    """Уставка хранится только при изменении: нужна последняя до начала периода и все изменения за него."""
    before = db.execute("SELECT timestamp,value FROM data WHERE channel=? AND timestamp<? ORDER BY timestamp DESC LIMIT 1",
                        (channel, since_ms)).fetchone()
    points = [[since_ms, float(before[1])]] if before else []
    for ts, value in db.execute("SELECT timestamp,value FROM data WHERE channel=? AND timestamp>=? AND timestamp<=? ORDER BY timestamp",
                                (channel, since_ms, until_ms)):
        if not points or points[-1][1] != float(value):
            points.append([ts, float(value)])
    return points


def value_at(points, ts):
    current = None
    for t, v in points:
        if t > ts:
            break
        current = v
    return current


def glitch_clause(db, ids, since_ms, until_ms):
    """Условие SQL, исключающее минуты вокруг пропадания датчика.

    База усредняет значения за интервал записи, поэтому рядом с записанным нулём лежат ложные значения
    вроде 6 °C, и порогом их не отсечь. Старые правила писали ноль при перезапуске драйвера; новые не пишут.
    """
    if "RoomTemp" not in ids:
        return ""
    rows = db.execute("SELECT timestamp FROM data WHERE channel=? AND timestamp>=? AND timestamp<=? AND CAST(value AS REAL)<=0.5",
                      (ids["RoomTemp"], since_ms - GLITCH_MARGIN_MS, until_ms)).fetchall()
    spans = []
    for (ts,) in rows:
        if spans and ts - GLITCH_MARGIN_MS <= spans[-1][1]:
            spans[-1][1] = ts + GLITCH_MARGIN_MS
        else:
            spans.append([ts - GLITCH_MARGIN_MS, ts + GLITCH_MARGIN_MS])
    return "".join(f" AND timestamp NOT BETWEEN {int(a)} AND {int(b)}" for a, b in spans[-MAX_GLITCH_SPANS:])


def presence_spans(db, channel, since_ms, until_ms, threshold=PRESENCE_THRESHOLD, merge_s=PRESENCE_MERGE_S, extra=()):
    """Периоды присутствия: [начало, конец].

    Посещение начинает только движение (channel, threshold). Шум и свет (extra: пары канал, порог) сами его не
    создают: они лишь расширяют посещение, если стоят рядом с движением в пределах паузы объединения.
    """
    query = "SELECT timestamp FROM data WHERE channel=? AND timestamp>=? AND timestamp<=? AND CAST(value AS REAL)>?"
    events = [(ts, True) for (ts,) in db.execute(query, (channel, since_ms, until_ms, threshold))]
    for source, limit in extra:
        events += [(ts, False) for (ts,) in db.execute(query, (source, since_ms, until_ms, limit))]
    spans, current, confirmed = [], None, False
    for ts, is_motion in sorted(events):
        if current is not None and ts - current[1] > merge_s * 1000:
            if confirmed:
                spans.append(current)
            current = None
        if current is None:
            current, confirmed = [ts, ts], False
        current[1] = ts
        confirmed = confirmed or is_motion
    if current is not None and confirmed:
        spans.append(current)
    return spans


def fetch_span(db, ids, since_ms, until_ms, bucket_ms, setpoints, fine=None):
    """Агрегаты по интервалам за отрезок: ряды, попадание в уставку и пуски компрессора."""
    glitches = glitch_clause(db, ids, since_ms, until_ms)
    series = {}
    for name in SERIES:
        if name not in ids:
            continue
        floor = ("AND CAST(value AS REAL)>0.5" if name in POSITIVE_ONLY else "") + (glitches if name in SENSOR_SERIES else "")
        step = (fine or {}).get(name, bucket_ms)
        rows = db.execute(f"""SELECT timestamp/? *? b, AVG(CAST(value AS REAL)), MIN(CAST(value AS REAL)), MAX(CAST(value AS REAL)), COUNT(*)
            FROM data WHERE channel=? AND timestamp>=? AND timestamp<=? {floor} GROUP BY b""",
                          (step, step, ids[name], since_ms, until_ms))
        series[name] = {r[0]: [r[0], r[1], r[2], r[3], r[4]] for r in rows}
    band = {}
    for name, target, half in BANDS:
        if name not in ids:
            continue
        counts = band.setdefault(name, {})
        edges = sorted({since_ms, *(t for t, _ in setpoints[target]), *(t for t, _ in setpoints[half])})
        edges = [t for t in edges if since_ms <= t <= until_ms] + [until_ms + 1]
        for start, end in zip(edges, edges[1:]):
            center, width = value_at(setpoints[target], start), value_at(setpoints[half], start)
            if center is None or width is None:
                continue
            for b, total, good in db.execute(f"""SELECT timestamp/? *? b, COUNT(*), SUM(ABS(CAST(value AS REAL)-?)<=?) FROM data
                    WHERE channel=? AND timestamp>=? AND timestamp<? AND CAST(value AS REAL)>0.5 {glitches} GROUP BY b""",
                                             (bucket_ms, bucket_ms, center, width + 1e-9, ids[name], start, end)):
                old = counts.get(b, (0, 0))
                counts[b] = (old[0] + total, old[1] + good)
    starts = {}
    if "OutdoorUnit" in ids:
        # Значение перед отрезком нужно, чтобы не потерять пуск на его границе.
        before = db.execute("SELECT CAST(value AS REAL) FROM data WHERE channel=? AND timestamp<? ORDER BY timestamp DESC LIMIT 1",
                            (ids["OutdoorUnit"], since_ms)).fetchone()
        previous = before[0] if before else None
        for ts, value in db.execute("SELECT timestamp, CAST(value AS REAL) FROM data WHERE channel=? AND timestamp>=? AND timestamp<=? ORDER BY timestamp",
                                    (ids["OutdoorUnit"], since_ms, until_ms)):
            if value > 0 and previous == 0:
                b = ts - ts % bucket_ms
                starts[b] = starts.get(b, 0) + 1
            previous = value
    return series, band, starts


class HistoryCache:
    """История за период. Законченные интервалы не меняются, поэтому при обновлении читается только хвост:
    полный подсчёт месяца на контроллере занимает около минуты."""

    def __init__(self, range_name, db_path=HISTORY_DB, clock=None, presence=None, keep_ms=None):
        self.presence_options = presence or (lambda: {"threshold": PRESENCE_THRESHOLD, "merge_s": PRESENCE_MERGE_S})
        self.range = range_name
        self.span_ms, self.bucket_ms = RANGES[range_name][0] * 1000, RANGES[range_name][1] * 1000
        self.db_path = db_path
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.series, self.band, self.starts = {}, {}, {}
        self.presence = []
        # Неделя при сдвиге считалась бы секунды, поэтому её интервалы держим в памяти на всю глубину.
        self.keep_ms = max(self.span_ms, PAN_DEPTH_MS if range_name == "7d" else 0) if keep_ms is None else keep_ms
        self.windows = {}
        self.refreshing = False
        self.fine = {**FINE_BUCKETS.get(range_name, {}), **{k: v for k, v in MIN_BUCKETS.items() if v > self.bucket_ms}}
        self.cut = None  # всё раньше этого момента уже посчитано окончательно
        self.lock = threading.Lock()
        self.result = None
        self.result_at = 0

    def _refresh(self, now_ms):
        since = now_ms - self.span_ms
        reach = now_ms - self.keep_ms
        oldest = reach - reach % self.bucket_ms
        db = connect_ro(self.db_path)
        try:
            ids = channel_ids(db, SERIES + SETPOINTS + [PRESENCE_CONTROL] + [x["control"] for x in PRESENCE_EXTRA.values()])
            options = self.presence_options()
            extra = [(ids[item["control"]], options[f"{key}_threshold"]) for key, item in PRESENCE_EXTRA.items()
                     if options.get(f"use_{key}") and item["control"] in ids]
            # Посещения за всю хранимую глубину: сдвинутая неделя берёт их отсюда, как и свои интервалы.
            self.presence = presence_spans(db, ids[PRESENCE_CONTROL], reach, now_ms, options["threshold"], options["merge_s"], extra) if PRESENCE_CONTROL in ids else []
            setpoints = {n: step_series(db, ids[n], since, now_ms) if n in ids else [] for n in SETPOINTS}
            start = oldest if self.cut is None else self.cut
            # Для попадания в уставку нужны её значения с начала пересчитываемого отрезка.
            for_span = {n: step_series(db, ids[n], start, now_ms) if n in ids else [] for n in SETPOINTS}
            series, band, starts = fetch_span(db, ids, start, now_ms, self.bucket_ms, for_span, self.fine)
        finally:
            db.close()
        for name, rows in series.items():
            table = self.series.setdefault(name, {})
            table.update(rows)
        for name, rows in band.items():
            self.band.setdefault(name, {}).update(rows)
        for table in [self.starts]:
            for key in [k for k in table if k >= start]:
                del table[key]
        self.starts.update(starts)
        self.cut = now_ms - now_ms % self.bucket_ms
        for table in [*self.series.values(), *self.band.values(), self.starts]:
            for key in [k for k in table if k < oldest]:
                del table[key]
        return self._build(since, now_ms, setpoints)

    def _build(self, since, now_ms, setpoints):
        low = since - since % self.bucket_ms
        inside = lambda table: {k: v for k, v in table.items() if low <= k <= now_ms}
        out = {}
        for name in SERIES:
            step = self.fine.get(name, self.bucket_ms)
            first = since - since % step
            rows = sorted((r for k, r in self.series.get(name, {}).items() if first <= k <= now_ms), key=lambda r: r[0])
            out[name] = [[r[0], round(r[1], 3), round(r[2], 3), round(r[3], 3)] for r in rows]
        summary = {"compressor_starts": sum(inside(self.starts).values()) if "OutdoorUnit" in self.series else None}
        for key, name, _target, _half in BAND_KEYS:
            rows = list(inside(self.series.get(name, {})).values())
            if rows:
                weight = sum(r[4] for r in rows)
                counts = inside(self.band.get(name, {})).values()
                total, good = sum(c[0] for c in counts), sum(c[1] for c in counts)
                summary[key] = {"avg": round(sum(r[1] * r[4] for r in rows) / weight, 2), "min": min(r[2] for r in rows),
                                "max": max(r[3] for r in rows), "in_band": round(100 * good / total, 1) if total else None}
        for key, name in (("compressor_duty", "OutdoorUnit"), ("humidifier_duty", "NozzlesRelay")):
            rows = list(inside(self.series.get(name, {})).values())
            if rows:
                summary[key] = round(100 * sum(r[1] for r in rows) / len(rows), 1)
        return {"range": self.range, "since": since, "until": now_ms, "bucket_ms": self.bucket_ms, "series_bucket": self.fine, "series": out,
                "setpoints": setpoints, "summary": summary, "presence": [p for p in self.presence if p[1] >= since and p[0] <= now_ms]}

    def window(self, end_ms):
        """История за период, сдвинутый в прошлое. Границы приводятся к разрешённой глубине."""
        now = self.clock()
        earliest = now - PAN_DEPTH_MS + self.span_ms
        if end_ms >= now - self.bucket_ms:
            return {**self.get(), "live": True}  # страница поймёт, что это снова текущие данные
        end = max(end_ms, earliest)
        end -= end % self.bucket_ms
        if self.keep_ms >= PAN_DEPTH_MS:
            with self.lock:
                if self.result is None:
                    self.result = self._refresh(now)
                    self.result_at = time.time()
                since = end - self.span_ms
                db = connect_ro(self.db_path)
                try:
                    ids = channel_ids(db, SETPOINTS)
                    setpoints = {n: step_series(db, ids[n], since, end) if n in ids else [] for n in SETPOINTS}
                finally:
                    db.close()
                return self._build(since, end, setpoints)
        with self.lock:
            hit = self.windows.get(end)
            if hit is None:
                hit = HistoryCache(self.range, self.db_path, self.clock, self.presence_options, keep_ms=self.span_ms)._refresh(end)
                if len(self.windows) >= WINDOW_CACHE:
                    self.windows.pop(next(iter(self.windows)))
                self.windows[end] = hit
            return hit

    def invalidate(self):
        with self.lock:
            self.result = None
            self.windows.clear()

    def _refresh_in_background(self):
        try:
            with self.lock:
                self.result = self._refresh(self.clock())
                self.result_at = time.time()
        except sqlite3.Error as exc:
            log.warning("история не обновлена: %s", exc)
        finally:
            self.refreshing = False

    def get(self):
        """Посетитель не ждёт пересчёт: получает готовый результат, а новый считается в фоне."""
        ready = self.result
        if ready is not None:
            if time.time() - self.result_at >= CACHE_S[self.range] and not self.refreshing:
                self.refreshing = True
                threading.Thread(target=self._refresh_in_background, daemon=True).start()
            return ready
        with self.lock:
            if self.result is None:
                self.result = self._refresh(self.clock())
                self.result_at = time.time()
            return self.result



WEATHER_DEVICE = "wine_cellar_weather"


class LiveState:
    """Текущие значения контролов контроллера из MQTT, только чтение."""

    def __init__(self):
        self.values = {}
        self.weather = {}
        self.updated = {}
        self.connected = False
        self.driver = None
        self.client = None
        self.catalog = {}  # все устройства шины: {устройство: {"title", "controls": {канал: {"meta", "value"}}}}
        self.catalog_lock = threading.Lock()

    def note_device(self, where, text):
        """Описание и текущие значения всех устройств - для выбора в меню «Устройства»."""
        parts = where.split("/", 5)
        if len(parts) < 4 or parts[1] != "devices":
            return
        with self.catalog_lock:
            dev = self.catalog.setdefault(parts[2], {"title": None, "controls": {}})
            if len(parts) == 4 and parts[3] == "meta":
                try:
                    title = json.loads(text).get("title") or {}
                    dev["title"] = title.get("ru") or title.get("en") or dev["title"]
                except (ValueError, AttributeError):
                    pass
            elif parts[3:] == ["meta", "name"]:
                dev["title"] = dev["title"] or text or None
            elif len(parts) >= 5 and parts[3] == "controls":
                rest = parts[4] + ("/" + parts[5] if len(parts) > 5 else "")
                if rest.endswith("/meta"):
                    control = rest[:-5]
                    try:
                        meta = json.loads(text) if text else None
                    except ValueError:
                        meta = None
                    if isinstance(meta, dict):
                        dev["controls"].setdefault(control, {"meta": {}, "value": ""})["meta"] = meta
                    elif not text:
                        dev["controls"].pop(control, None)
                elif "/" not in rest:
                    dev["controls"].setdefault(rest, {"meta": {}, "value": ""})["value"] = text

    def devices_snapshot(self):
        with self.catalog_lock:
            return {d: {"title": v["title"], "controls": {c: dict(x) for c, x in v["controls"].items()}} for d, v in self.catalog.items()}

    def publish_setting(self, name, value):
        payload = ("1" if value else "0") if isinstance(value, bool) else f"{value:g}"
        self.client.publish(f"/devices/{CTRL}/controls/{name}/on", payload, qos=1)

    def start(self):
        import paho.mqtt.client as mqtt
        prefix = f"/devices/{CTRL}/controls/"
        driver_topic = f"/devices/{CTRL}/meta/driver"
        weather_prefix = f"/devices/{WEATHER_DEVICE}/controls/"

        def on_connect(client, _u, _f, reason, _p):
            if not reason.is_failure:
                client.subscribe(prefix + "+")
                client.subscribe(driver_topic)
                client.subscribe(weather_prefix + "+")
                client.subscribe([(t, 0) for t in ("/devices/+/meta", "/devices/+/meta/name", "/devices/+/controls/+/meta", "/devices/+/controls/+")])
                self.connected = True

        def on_disconnect(_c, _u, _f, _r, _p):
            self.connected = False

        def on_message(_c, _u, msg):
            self.note_device(msg.topic, msg.payload.decode("utf-8", "replace"))
            if not (msg.topic == driver_topic or msg.topic.startswith(weather_prefix) or msg.topic.startswith(prefix)):
                return
            if msg.topic.startswith(prefix) and "/" in msg.topic[len(prefix):]:
                return  # /meta и /on своих ячеек
            if msg.topic == driver_topic:
                self.driver = msg.payload.decode("utf-8", "replace") or None
                return
            if msg.topic.startswith(weather_prefix):
                name, text = msg.topic[len(weather_prefix):], msg.payload.decode("utf-8", "replace")
                if text == "":
                    self.weather.pop(name, None)
                else:
                    self.weather[name] = text
                return
            name = msg.topic[len(prefix):]
            text = msg.payload.decode("utf-8", "replace")
            if text == "":
                self.values.pop(name, None)
            else:
                self.values[name] = text
                self.updated[name] = int(time.time() * 1000)

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="wb-winecellar-web")
        client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message
        client.connect_async(MQTT_HOST, 1883, 30)
        client.loop_start()
        self.client = client

    def snapshot(self):
        return {"connected": self.connected, "values": dict(self.values), "weather": dict(self.weather),
                "age_s": (int(time.time() * 1000) - max(self.updated.values())) // 1000 if self.updated else None}


# Пароль администратора проверяет сам Wiren Board через свой сервис входа. Пароль здесь не хранится.
WB_AUTH_SOCKET = os.environ.get("WINE_CELLAR_WB_AUTH_SOCKET", "/tmp/wb-homeui.socket")
UNLOCK_COOKIE = "wc_unlock"
UNLOCK_S = 15 * 60
UNLOCK_FAILS = 5  # столько неверных паролей подряд, затем пауза
UNLOCK_PAUSE_S = 300


class WbAuthUnavailable(Exception):
    pass


class WbNoUsers(Exception):
    """В Wiren Board не заведены пользователи: веб-интерфейс открыт всем, пароля нет."""


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def wb_request(method, path, body=None, cookie=None, socket_path=None):
    try:
        conn = _UnixConnection(socket_path or WB_AUTH_SOCKET)
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res.status, data, res.getheader("Set-Cookie") or ""
    except OSError as exc:
        raise WbAuthUnavailable(str(exc)) from None


def wb_check_admin(password, socket_path=None):
    """Верен ли пароль одного из администраторов Wiren Board. Вход, созданный проверкой, сразу закрывается.

    Пустой пароль только проверяет, есть ли пользователи: без них WbNoUsers, иначе None (вход не пробовался)."""
    code, data, _ = wb_request("GET", "/users", socket_path=socket_path)
    if code != 200:
        raise WbAuthUnavailable(f"список пользователей: {code}")
    try:
        users = json.loads(data)
        admins = [u["login"] for u in users if u.get("type") == "admin"]
    except (ValueError, TypeError, KeyError, AttributeError):
        raise WbAuthUnavailable("непонятный список пользователей") from None
    if not users:
        raise WbNoUsers()
    if not admins:
        raise WbAuthUnavailable("в Wiren Board нет пользователя-администратора")
    if not password:
        return None
    for login in admins:
        code, _, set_cookie = wb_request("POST", "/auth/login", {"login": login, "password": password}, socket_path=socket_path)
        if code == 200:
            session = SimpleCookie(set_cookie).get("id")
            if session is not None:
                wb_request("POST", "/auth/logout", cookie=f"id={session.value}", socket_path=socket_path)
            return True
        if code not in (401, 403):
            raise WbAuthUnavailable(f"вход: {code}")
    return False


class Unlocks:
    """Допуск к «Настройкам» и «Параметрам» на UNLOCK_S после пароля администратора, продлевается работой."""

    def __init__(self, check, clock=time.time):
        self.check, self.clock = check, clock
        self.tokens, self.fails, self.paused_until = {}, 0, 0
        self.lock = threading.Lock()

    def valid(self, token):
        now = self.clock()
        with self.lock:
            self.tokens = {t: e for t, e in self.tokens.items() if e > now}
            if token and token in self.tokens:
                self.tokens[token] = now + UNLOCK_S
                return True
        return False

    def unlock(self, password):
        """Возвращает (токен, None) или (None, текст ошибки)."""
        now = self.clock()
        with self.lock:
            if now < self.paused_until:
                return None, f"Слишком много неверных попыток, подождите {int(self.paused_until - now) // 60 + 1} мин"
        if not isinstance(password, str) or len(password) > 200:
            return None, "Введите пароль"
        try:
            ok = self.check(password)
        except WbNoUsers:
            # Как и сам Wiren Board без пользователей: вход открыт, пароль не спрашивается.
            ok = True
        except WbAuthUnavailable as exc:
            log.error("проверка пароля Wiren Board недоступна: %s", exc)
            message = "В Wiren Board нет пользователя-администратора" if "администратора" in str(exc) else "Проверка пароля Wiren Board недоступна"
            return None, message
        if ok is None or (not password and not ok):
            return None, "Введите пароль"
        with self.lock:
            if not ok:
                self.fails += 1
                log.warning("неверный пароль администратора, попытка %d", self.fails)
                if self.fails >= UNLOCK_FAILS:
                    self.fails, self.paused_until = 0, now + UNLOCK_PAUSE_S
                return None, "Неверный пароль"
            self.fails = 0
            token = secrets.token_urlsafe(32)
            self.tokens[token] = now + UNLOCK_S
            return token, None


class SystemStats:
    """Загрузка процессора, память, температуры процессора и платы. Только для администратора."""

    def __init__(self, proc="/proc", sys_dir="/sys", clock=time.monotonic):
        self.proc, self.sys, self.clock = proc, sys_dir, clock
        self.prev = None  # (busy, total) прошлого замера процессора
        self.cpu = None
        self.lock = threading.Lock()

    def _cpu(self):
        with open(os.path.join(self.proc, "stat"), encoding="ascii") as f:
            parts = [int(x) for x in f.readline().split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total = sum(parts[:8])
        if self.prev and total > self.prev[1]:
            self.cpu = round(100 * (1 - (idle - self.prev[0]) / (total - self.prev[1])), 1)
        self.prev = (idle, total)
        return self.cpu

    def _memory(self):
        info = {}
        with open(os.path.join(self.proc, "meminfo"), encoding="ascii") as f:
            for line in f:
                key, _, rest = line.partition(":")
                info[key] = int(rest.split()[0])
        return round(100 * (1 - info["MemAvailable"] / info["MemTotal"]), 1)

    def _cpu_temp(self):
        zones = os.path.join(self.sys, "class", "thermal")
        found = []
        for name in sorted(os.listdir(zones)) if os.path.isdir(zones) else []:
            try:
                with open(os.path.join(zones, name, "type"), encoding="ascii") as f:
                    kind = f.read().strip()
                with open(os.path.join(zones, name, "temp"), encoding="ascii") as f:
                    value = int(f.read().strip()) / 1000
            except (OSError, ValueError):
                continue
            found.append((kind, value))
        cpu = [v for k, v in found if "cpu" in k]
        return round(cpu[0], 1) if cpu else (round(max(v for _, v in found), 1) if found else None)

    def _board_temp(self):
        """Датчик температуры платы (у Wiren Board это hwmon с «pcb» в названии)."""
        base = os.path.join(self.sys, "class", "hwmon")
        for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            try:
                with open(os.path.join(base, name, "name"), encoding="ascii") as f:
                    kind = f.read().strip()
                if "pcb" not in kind and "board" not in kind:
                    continue
                with open(os.path.join(base, name, "temp1_input"), encoding="ascii") as f:
                    return round(int(f.read().strip()) / 1000, 1)
            except (OSError, ValueError):
                continue
        return None

    def snapshot(self):
        with self.lock:
            out = {}
            for key, read in (("cpu", self._cpu), ("memory", self._memory), ("cpu_temp", self._cpu_temp), ("board_temp", self._board_temp)):
                try:
                    out[key] = read()
                except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError):
                    out[key] = None
            return out


class App:
    view_external_port = 27100

    def __init__(self, live, history_db=HISTORY_DB, clock=None, links=None, settings=None, telegram_sender=None, admin_check=None):
        self.live = live
        self.unlocks = Unlocks(admin_check or wb_check_admin)
        self.system = SystemStats()
        self.links = links or LinkStore()
        self.settings = settings or SettingsStore()
        self.telegram_sender = telegram_sender or telegram_send
        self.caches = {name: HistoryCache(name, history_db, clock, self.settings.presence) for name in RANGES}

    def warm(self):
        """Длинные периоды считаются заранее, чтобы первый посетитель не ждал минуту."""
        for name in RANGES:
            try:
                self.caches[name].get()
            except sqlite3.Error as exc:
                log.warning("база истории недоступна: %s", exc)

    def history(self, range_name):
        return self.caches[range_name].get()

    def devices(self):
        """Меню «Устройства»: роли, подходящие каналы шины с текущими значениями и сделанные назначения."""
        found = self.live.devices_snapshot() if hasattr(self.live, "devices_snapshot") else {}
        return {"groups": [roles.REQUIRED, roles.OPTIONAL],
                "roles": [{k: r[k] for k in ("key", "title", "group", "note", "device") if k in r} for r in roles.ROLES],
                "options": roles.catalog(found), "saved": self.settings.devices()}

    def climate(self):
        values = self.live.snapshot()["values"]
        out = {}
        for name in CLIMATE_LIMITS:
            try:
                out[name] = float(values[name])
            except (KeyError, ValueError):
                out[name] = None
        out["SystemEnabled"] = values.get("SystemEnabled", "1") in ("1", "true")
        return out

    def service_active(self):
        return getattr(self.live, "driver", None) == CONTROL_DRIVER

    def viewer_state(self):
        state = self.live.snapshot()
        return {"connected": state["connected"], "age_s": state["age_s"], "values": state["values"], "weather": state.get("weather", {}),
                "appearance": self.settings.appearance(), "installed": self.installed()}

    def installed(self):
        """Какие устройства назначены: страница не показывает того, чего нет."""
        return {key: bool(value) for key, value in self.settings.devices().items()}

    def state(self):
        state = self.live.snapshot()
        state["appearance"] = self.settings.appearance()
        state["installed"] = self.installed()
        state["system"] = self.system.snapshot()
        return state


class LinkStore:
    """Ссылки на просмотр. Хранится только хеш токена: сам токен показывается один раз при создании."""

    def __init__(self, path=LINKS_FILE):
        self.path = path
        self.lock = threading.Lock()
        self.links = []
        self.saved_at = 0
        try:
            with open(path, encoding="utf-8") as f:
                self.links = json.load(f)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.error("файл ссылок не прочитан, все ссылки считаются недействительными: %s", exc)

    def _save(self):
        write_private(self.path, self.links)
        self.saved_at = time.time()

    @staticmethod
    def _hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def create(self, name, days, now_ms=None):
        now_ms = now_ms or int(time.time() * 1000)
        token = secrets.token_urlsafe(32)
        link = {"id": secrets.token_hex(8), "name": name, "hash": self._hash(token), "created": now_ms,
                "expires": now_ms + days * 86400000 if days else None, "seen": None}
        with self.lock:
            if len(self.links) >= MAX_LINKS:
                raise ValueError("слишком много ссылок")
            self.links.append(link)
            self._save()
        return token, self.public(link)

    def revoke(self, link_id):
        with self.lock:
            before = len(self.links)
            self.links = [x for x in self.links if x["id"] != link_id]
            if len(self.links) == before:
                return False
            self._save()
            return True

    def check(self, token, now_ms=None):
        now_ms = now_ms or int(time.time() * 1000)
        digest = self._hash(token)
        with self.lock:
            for link in self.links:
                if hmac.compare_digest(link["hash"], digest):
                    if link["expires"] and now_ms >= link["expires"]:
                        return False
                    link["seen"] = now_ms
                    if time.time() - self.saved_at >= LINK_SEEN_SAVE_S:
                        self._save()
                    return True
        return False

    @staticmethod
    def public(link):
        return {k: link[k] for k in ("id", "name", "created", "expires", "seen")}

    def listing(self):
        with self.lock:
            return [self.public(x) for x in self.links]


def write_private(path, data):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # в Windows файл может ненадолго держать другая программа
            if attempt + 1 == REPLACE_ATTEMPTS:
                raise
            time.sleep(0.1)


def clean_telegram(form, current):
    """Проверяет форму и возвращает новые настройки. Пустой токен или прокси означают «не менять»."""
    result = dict(current)
    result["enabled"] = bool(form.get("enabled", current.get("enabled", True)))
    label = str(form.get("label", current.get("label", ""))).strip()
    if len(label) > 60:
        raise ValueError("Подпись сообщений длиннее 60 символов")
    result["label"] = label
    chats = re.sub(r"\s+", "", str(form.get("chat_ids", current.get("chat_ids", ""))))
    if chats and not re.fullmatch(r"-?\d+(,-?\d+)*", chats):
        raise ValueError("Получатели: числовые идентификаторы через запятую")
    result["chat_ids"] = chats
    token = str(form.get("token") or "").strip()
    if token:
        if not re.fullmatch(r"\d+:[\w-]{20,}", token):
            raise ValueError("Токен бота выглядит неверно")
        result["token"] = token
    if form.get("clear_proxy"):
        result["proxy"] = ""
    else:
        proxy = str(form.get("proxy") or "").strip()
        if proxy:
            parsed = urlparse(proxy)
            if parsed.scheme not in ("socks5", "socks5h", "http", "https") or not parsed.hostname:
                raise ValueError("Прокси: укажите адрес вида socks5h://хост:порт")
            result["proxy"] = proxy
    return result


def clean_climate(form):
    """Проверяет уставки. Возвращает значения для записи в контроллер."""
    out = {}
    for name, (low, high) in CLIMATE_LIMITS.items():
        if name in form:
            try:
                value = float(form[name])
            except (TypeError, ValueError):
                raise ValueError("Неверное значение уставки") from None
            if not low <= value <= high:
                raise ValueError(f"Значение вне допустимых границ {low}…{high}")
            out[name] = value
    if "SystemEnabled" in form:
        out["SystemEnabled"] = bool(form["SystemEnabled"])
    return out


def clean_presence(form, current):
    try:
        threshold = float(form.get("threshold", current["threshold"]))
        merge_s = float(form.get("merge_s", current["merge_s"]))
    except (TypeError, ValueError):
        raise ValueError("Неверные настройки присутствия") from None
    if not PRESENCE_LIMITS[0] <= threshold <= PRESENCE_LIMITS[1]:
        raise ValueError(f"Порог присутствия вне границ {PRESENCE_LIMITS[0]}…{PRESENCE_LIMITS[1]}")
    if not PRESENCE_MERGE_LIMITS[0] <= merge_s <= PRESENCE_MERGE_LIMITS[1]:
        raise ValueError(f"Объединение показаний вне границ {PRESENCE_MERGE_LIMITS[0]}…{PRESENCE_MERGE_LIMITS[1]} с")
    result = {"threshold": threshold, "merge_s": merge_s}
    for key, item in PRESENCE_EXTRA.items():
        result[f"use_{key}"] = bool(form.get(f"use_{key}", current[f"use_{key}"]))
        try:
            value = float(form.get(f"{key}_threshold", current[f"{key}_threshold"]))
        except (TypeError, ValueError):
            raise ValueError("Неверные настройки присутствия") from None
        low, high = item["limits"]
        if not low <= value <= high:
            raise ValueError(f"Порог {item['name']} вне границ {low:g}…{high:g}")
        result[f"{key}_threshold"] = value
    return result


def clean_appearance(form):
    """Проверяет оформление. Возвращает (настройки, новая картинка или None, убрать ли картинку)."""
    blur = int(form.get("blur", DEFAULT_BLUR))
    if not 0 <= blur <= BLUR_MAX:
        raise ValueError("Неверная сила размытия")
    smooth = int(form.get("smooth", DEFAULT_SMOOTH))
    if not 1 <= smooth <= SMOOTH_MAX:
        raise ValueError("Неверная степень сглаживания")
    image, remove = None, False
    background = form.get("background", "keep")
    if background == "remove":
        remove = True
    elif background != "keep":
        prefix = "data:image/jpeg;base64,"
        if not isinstance(background, str) or not background.startswith(prefix):
            raise ValueError("Фон должен быть картинкой")
        try:
            image = base64.b64decode(background[len(prefix):], validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("Картинка фона повреждена") from None
        if len(image) > MAX_BACKGROUND_BYTES or not image.startswith(b"\xff\xd8\xff"):
            raise ValueError("Картинка фона не подходит")
    look = {"blur_on": bool(form.get("blur_on")), "blur": blur, "smooth_on": bool(form.get("smooth_on", True)), "smooth": smooth}
    if "title" in form:
        title = " ".join(str(form["title"]).split())
        if len(title) > TITLE_MAX:
            raise ValueError(f"Заголовок длиннее {TITLE_MAX} символов")
        look["title"] = title
    return look, image, remove


class SettingsStore:
    """Настройки сервиса. Токен и пароль прокси наружу не отдаются: страница получает только признак «задан»."""

    def __init__(self, path=SETTINGS_FILE):
        self.path = path
        self.lock = threading.Lock()
        self.data = {}
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.error("файл настроек не прочитан: %s", exc)

    def telegram(self):
        with self.lock:
            return dict(self.data.get("telegram", {}))

    def public(self):
        tg = self.telegram()
        proxy = urlparse(tg.get("proxy") or "")
        return {"presence": self.presence(), "appearance": self.appearance(), "telegram": {"enabled": tg.get("enabled", True), "label": tg.get("label", ""), "chat_ids": tg.get("chat_ids", ""),
                             "token_set": bool(tg.get("token")),
                             "proxy_host": f"{proxy.hostname}:{proxy.port}" if proxy.hostname and proxy.port else (proxy.hostname or "")}}

    @property
    def background_path(self):
        return os.path.join(os.path.dirname(self.path) or ".", "background.jpg")

    def appearance(self):
        with self.lock:
            look = self.data.get("appearance", {})
            return {"blur_on": look.get("blur_on", False), "blur": look.get("blur", DEFAULT_BLUR), "version": look.get("version", 0),
                    "smooth_on": look.get("smooth_on", True), "smooth": look.get("smooth", DEFAULT_SMOOTH),
                    "title": look.get("title") or DEFAULT_TITLE, "has_background": os.path.exists(self.background_path)}

    def save_appearance(self, value, image, remove):
        with self.lock:
            value["version"] = self.data.get("appearance", {}).get("version", 0)
            value.setdefault("title", self.data.get("appearance", {}).get("title", ""))
            if image is not None:
                tmp = self.background_path + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(image)
                os.replace(tmp, self.background_path)
                value["version"] += 1
            elif remove:
                try:
                    os.remove(self.background_path)
                except FileNotFoundError:
                    pass
                value["version"] += 1
            self.data["appearance"] = value
            write_private(self.path, self.data)

    def presence(self):
        with self.lock:
            saved = self.data.get("presence", {})
            result = {"threshold": saved.get("threshold", PRESENCE_THRESHOLD), "merge_s": saved.get("merge_s", PRESENCE_MERGE_S)}
            for key, item in PRESENCE_EXTRA.items():
                result[f"use_{key}"] = saved.get(f"use_{key}", False)
                result[f"{key}_threshold"] = saved.get(f"{key}_threshold", item["default"])
            return result

    def save_presence(self, value):
        with self.lock:
            self.data["presence"] = value
            write_private(self.path, self.data)

    def save_telegram(self, value):
        with self.lock:
            self.data["telegram"] = value
            write_private(self.path, self.data)

    def params(self):
        with self.lock:
            return dict(self.data.get("params", {}))

    def save_params(self, value):
        with self.lock:
            self.data["params"] = value
            write_private(self.path, self.data)

    def devices(self):
        """Назначения устройств; без раздела в файле - назначения по умолчанию (devices.DEFAULTS)."""
        with self.lock:
            saved = self.data.get("devices")
        return roles.resolve(saved if isinstance(saved, dict) else None)

    def save_devices(self, value):
        with self.lock:
            self.data["devices"] = value
            write_private(self.path, self.data)


def telegram_send(cfg, text):
    """Отправляет сообщение всем получателям. Возвращает текст ошибки или None."""
    token, chats = cfg.get("token"), [c for c in (cfg.get("chat_ids") or "").split(",") if c]
    if not token:
        return "Не задан токен бота"
    if not chats:
        return "Не заданы получатели"
    label = cfg.get("label") or ""
    full = f"{label}: {text}" if label else text
    for chat in chats:
        args = ["curl", "-sS", "--max-time", str(TELEGRAM_TIMEOUT_S)]
        if cfg.get("proxy"):
            args += ["-x", cfg["proxy"]]
        args += ["-X", "POST", f"https://api.telegram.org/bot{token}/sendMessage",
                 "--data-urlencode", f"chat_id={chat}", "--data-urlencode", f"text={full}"]
        try:
            run = subprocess.run(args, capture_output=True, text=True, timeout=TELEGRAM_TIMEOUT_S + 5)
        except (OSError, subprocess.TimeoutExpired):
            return "Нет ответа от Telegram"
        if run.returncode != 0:
            return f"Telegram недоступен (код curl {run.returncode})"
        try:
            reply = json.loads(run.stdout)
        except ValueError:
            return "Непонятный ответ Telegram"
        if not reply.get("ok"):
            return "Telegram отклонил запрос: " + str(reply.get("description", ""))[:200]
    return None


class BaseHandler(BaseHTTPRequestHandler):
    app = None

    def _send(self, code, body, ctype, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, data):
        self._send(code, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(), "application/json; charset=utf-8")

    def _history(self, query):
        params = parse_qs(query)
        name = params.get("range", ["24h"])[0]
        if name not in RANGES:
            return self._json(400, {"error": "неизвестный период"})
        if "end" not in params:
            return self._json(200, self.app.history(name))
        if name == FIXED_RANGE:
            return self._json(400, {"error": "месяц не сдвигается"})
        try:
            end = int(params["end"][0])
        except ValueError:
            return self._json(400, {"error": "неверная граница периода"})
        self._json(200, self.app.caches[name].window(end))

    def _background(self):
        # Адрес содержит версию картинки, поэтому её можно кешировать надолго.
        try:
            with open(self.app.settings.background_path, "rb") as f:
                self._send(200, f.read(), "image/jpeg", "private, max-age=2592000")
        except FileNotFoundError:
            self._send(404, "Фон не задан.".encode(), "text/plain; charset=utf-8")

    def _guarded(self, action):
        try:
            action()
        except sqlite3.Error as exc:
            log.warning("база истории недоступна: %s", exc)
            self._json(503, {"error": "база истории недоступна"})
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


# Эти адреса открываются только после пароля администратора.
PROTECTED = {"/api/settings", "/api/params", "/api/telegram/test"}


class AdminHandler(BaseHandler):
    """Основной порт: сюда попадают только через авторизацию Wiren Board."""

    def do_GET(self):
        self._guarded(self._get)

    def _get(self):
        url = urlparse(self.path)
        if url.path == "/":
            self._send(200, page(), "text/html; charset=utf-8")
        elif url.path == "/api/state":
            self._json(200, self.app.state())
        elif url.path == "/api/history":
            self._history(url.query)
        elif url.path == "/background.jpg":
            self._background()
        elif url.path in PROTECTED and not self._unlocked():
            self._json(401, {"error": "Нужен пароль администратора", "need_password": True})
        elif url.path == "/api/params":
            self._json(200, {**tunables.schema(), "saved": self.app.settings.params(), "service_active": self.app.service_active(),
                             "climate": self.app.climate(), "presence": self.app.settings.presence(), "devices": self.app.devices()})
        elif url.path == "/api/settings":
            self._json(200, {**self.app.settings.public(), "climate": self.app.climate(), "service_active": self.app.service_active(), "links": self.app.links.listing(), "view_port": self.app.view_external_port})
        else:
            self._json(404, {"error": "не найдено"})

    def _unlocked(self):
        cookie = SimpleCookie(self.headers.get("Cookie") or "").get(UNLOCK_COOKIE)
        return self.app.unlocks.valid(cookie.value if cookie else None)

    def _unlock(self, data):
        token, error = self.app.unlocks.unlock(data.get("password"))
        if error:
            return self._json(403, {"error": error})
        body = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Set-Cookie", f"{UNLOCK_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict")
        self.end_headers()
        self.wfile.write(body)

    def _same_origin(self):
        # Авторизация в куках: без этой проверки чужой сайт мог бы создать ссылку от имени администратора.
        origin = self.headers.get("Origin")
        # Прокси gate передаёт Host без порта, поэтому сравниваем только имя.
        return bool(origin) and urlparse(origin).hostname == urlparse("//" + self.headers.get("Host", "")).hostname

    def _drain_body(self):
        # Закрытие сокета с непрочитанным телом обрывает соединение раньше, чем клиент получит ответ.
        length = int(self.headers.get("Content-Length") or 0)
        if 0 < length <= MAX_SETTINGS_BODY:
            self.rfile.read(length)

    def _read_json(self, limit):
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= limit:
            raise ValueError("Слишком большой запрос")
        data = json.loads(self.rfile.read(length))
        if not isinstance(data, dict):
            raise ValueError("Неверный запрос")
        return data

    def do_POST(self):
        if not self._same_origin():
            self._drain_body()
            return self._json(403, {"error": "запрос с другого сайта"})
        path = urlparse(self.path).path
        if path in PROTECTED and not self._unlocked():
            self._drain_body()
            return self._json(401, {"error": "Время доступа истекло, введите пароль администратора", "need_password": True})
        if path == "/api/unlock":
            handler, limit = self._unlock, MAX_BODY
        elif path == "/api/settings":
            handler, limit = self._save_settings, MAX_SETTINGS_BODY
        elif path == "/api/telegram/test":
            handler, limit = self._test_telegram, MAX_BODY
        elif path == "/api/params":
            handler, limit = self._save_params, MAX_BODY
        else:
            return self._json(404, {"error": "не найдено"})
        try:
            handler(self._read_json(limit))
        except ValueError as exc:
            self._json(400, {"error": str(exc) or "Неверный запрос"})
        except OSError as exc:
            # Без ответа страница показала бы обрыв соединения вместо понятной ошибки.
            log.error("настройки не сохранены: %s", exc)
            self._json(500, {"error": "Не удалось записать настройки на контроллере"})

    def _save_settings(self, data):
        """Сохранение одной кнопкой: сначала проверка всего, затем применение, чтобы ошибка не оставила половину."""
        links = data.get("links") or {}
        create = []
        for item in links.get("create") or []:
            name, days = str(item.get("name", "")).strip()[:60], int(item.get("days") or 0)
            if not name:
                raise ValueError("У ссылки должно быть название")
            if not 0 <= days <= 3650:
                raise ValueError("Неверный срок ссылки")
            create.append((name, days))
        telegram = clean_telegram(data["telegram"], self.app.settings.telegram()) if "telegram" in data else None
        appearance = clean_appearance(data["appearance"]) if "appearance" in data else None
        climate = clean_climate(data["climate"]) if "climate" in data else {}
        presence = clean_presence(data["presence"], self.app.settings.presence()) if "presence" in data else None
        self._apply_climate_presence(climate, presence)
        if telegram is not None:
            self.app.settings.save_telegram(telegram)
        if appearance is not None:
            self.app.settings.save_appearance(*appearance)
        for link_id in links.get("revoke") or []:
            self.app.links.revoke(str(link_id))
        created = []
        for name, days in create:
            token, link = self.app.links.create(name, days)
            created.append({"token": token, "name": link["name"]})
        self._json(200, {"created": created})

    def _apply_climate_presence(self, climate, presence):
        if presence is not None and presence != self.app.settings.presence():
            self.app.settings.save_presence(presence)
            for cache in self.app.caches.values():
                cache.invalidate()
        current = self.app.climate()
        for name, value in climate.items():
            if current.get(name) != value:
                self.app.live.publish_setting(name, value)

    def _save_params(self, data):
        """Окно «Параметры»: уставки, присутствие и тонкие параметры. Сначала проверяется всё, затем применяется."""
        values = tunables.clean(data.get("params"))
        climate = clean_climate(data["climate"]) if "climate" in data else {}
        presence = clean_presence(data["presence"], self.app.settings.presence()) if "presence" in data else None
        mapping = roles.clean(data["devices"]) if "devices" in data else None
        if mapping is not None and mapping != self.app.settings.devices():
            self.app.settings.save_devices(mapping)
        self.app.settings.save_params(values)
        self._apply_climate_presence(climate, presence)
        self._json(200, {"saved": values})

    def _test_telegram(self, data):
        cfg = clean_telegram(data, self.app.settings.telegram())
        error = self.app.telegram_sender(cfg, "✅ Проверка: уведомления настроены")
        self._json(200, {"ok": error is None, "error": error})


class ViewHandler(BaseHandler):
    """Порт ссылок на просмотр: без авторизации, поэтому только чтение показаний и только с токеном."""

    def _read_only(self):
        length = int(self.headers.get("Content-Length") or 0)
        if 0 < length <= MAX_SETTINGS_BODY:
            self.rfile.read(length)  # закрытие с непрочитанным телом оборвало бы соединение до ответа
        self._send(405, "Только просмотр.".encode(), "text/plain; charset=utf-8")

    do_POST = do_PUT = do_DELETE = do_PATCH = _read_only

    def do_GET(self):
        self._guarded(self._get)

    def _get(self):
        url = urlparse(self.path)
        parts = url.path.split("/")
        # /v/<токен>/, /v/<токен>/api/state, /v/<токен>/api/history
        if len(parts) < 4 or parts[1] != "v" or not self.app.links.check(parts[2]):
            return self._send(404, "Ссылка недействительна.".encode(), "text/plain; charset=utf-8")
        rest = "/".join(parts[3:])
        if rest == "":
            self._send(200, page(view=True), "text/html; charset=utf-8")
        elif rest == "background.jpg":
            self._background()
        elif rest == "api/state":
            self._json(200, self.app.viewer_state())
        elif rest == "api/history":
            self._history(url.query)
        else:
            self._send(404, "Не найдено.".encode(), "text/plain; charset=utf-8")


def serve(app, port=PORT, handler=AdminHandler):
    return ThreadingHTTPServer(("127.0.0.1", port), type("Bound", (handler,), {"app": app}))


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    live = LiveState()
    live.start()
    app = App(live)
    server = serve(app)
    view = serve(app, VIEW_PORT, ViewHandler)
    threading.Thread(target=view.serve_forever, daemon=True).start()
    threading.Thread(target=app.warm, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    log.info("страница на 127.0.0.1:%s, просмотр на 127.0.0.1:%s", PORT, VIEW_PORT)
    server.serve_forever()


if __name__ == "__main__":
    main()
