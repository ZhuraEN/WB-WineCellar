"""Погода снаружи по Open-Meteo (без ключа и регистрации).

Устройство «Погода снаружи» (wine_cellar_weather). Сеть - через curl:
напрямую, а если провайдер не пускает к сайту - через прокси из настроек Telegram.
"""
import json
import logging
import subprocess
import threading
import time

log = logging.getLogger("wb-winecellar.weather")

DEVICE = "wine_cellar_weather"
TITLE = "Погода снаружи (онлайн-прогноз)"
CURL_TIMEOUT_S = 15
CONNECT_TIMEOUT_S = 5
HPA_TO_MMHG = 0.750062
FORECAST_STEPS = 96  # 96 * 15 мин = сутки вперёд - окно поиска ближайших осадков
NO_PRECIP = "-"
OUTDOOR_FRESH_S = 3600

# (порядок, тип, единицы, точность, название) - как в правиле
CELLS = {
    "OutdoorTemp": (1, "value", "deg C", 0.1, "Наружная температура"),
    "OutdoorHumidity": (2, "value", "%", 1, "Наружная влажность"),
    "OutdoorPressure": (3, "value", "мм р.с.", 0.1, "Атмосферное давление"),
    "OutdoorWindSpeed": (4, "value", "m/s", 0.1, "Скорость ветра"),
    "RainNow": (5, "switch", None, None, "Дождь сейчас"),
    "ShowersNow": (6, "switch", None, None, "Ливень сейчас"),
    "SnowfallNow": (7, "switch", None, None, "Снег сейчас"),
    "PrecipStart": (8, "text", None, None, "Начало осадков (прогноз)"),
    "PrecipEnd": (9, "text", None, None, "Конец осадков (прогноз)"),
    "WeatherOk": (10, "switch", None, None, "Данные погоды актуальны"),
    "LastUpdate": (11, "text", None, None, "Время последнего обновления"),
    "PrecipNow": (12, "text", None, None, "Осадки сейчас"),
}

# Осадки по коду погоды WMO, который отдаёт Open-Meteo. Коды без осадков (ясно, облачно, туман) - «нет».
PRECIP_BY_CODE = {
    51: "Идёт морось", 53: "Идёт морось", 55: "Идёт сильная морось", 56: "Идёт ледяная морось", 57: "Идёт ледяная морось",
    61: "Идёт небольшой дождь", 63: "Идёт дождь", 65: "Идёт сильный дождь", 66: "Идёт ледяной дождь", 67: "Идёт ледяной дождь",
    71: "Идёт небольшой снег", 73: "Идёт снег", 75: "Идёт сильный снег", 77: "Идёт снежная крупа",
    80: "Идёт ливень", 81: "Идёт ливень", 82: "Идёт сильный ливень", 85: "Идёт снегопад", 86: "Идёт сильный снегопад",
    95: "Гроза", 96: "Гроза с градом", 99: "Гроза с сильным градом",
}
NO_PRECIP_TEXT = "нет"


def url(lat, lon):
    return (f"https://api.open-meteo.com/v1/forecast?latitude={round(lat, 6)}&longitude={round(lon, 6)}"
            "&current=temperature_2m,relative_humidity_2m,pressure_msl,wind_speed_10m,rain,showers,snowfall,weather_code"
            f"&minutely_15=precipitation&forecast_minutely_15={FORECAST_STEPS}&wind_speed_unit=ms&timezone=auto")


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return None if n != n else n


def _forecast_time(iso_local):
    """Open-Meteo с timezone=auto отдаёт местное время "ГГГГ-ММ-ДДTЧЧ:ММ"."""
    return f"{iso_local[11:16]} {iso_local[8:10]}/{iso_local[5:7]}/{iso_local[0:4]}"


def precipitation_window(minutely, precip_now):
    """Ближайшие границы осадков в 15-минутном прогнозе: (начало, конец), "-" если границы нет."""
    times = (minutely or {}).get("time") or []
    amounts = (minutely or {}).get("precipitation") or []
    start = end = NO_PRECIP
    pairs = list(zip(times, amounts))
    if precip_now:
        end = next((_forecast_time(t) for t, a in pairs if (a or 0) <= 0), NO_PRECIP)
        return start, end
    first = next((i for i, (_t, a) in enumerate(pairs) if (a or 0) > 0), None)
    if first is not None:
        start = _forecast_time(pairs[first][0])
        end = next((_forecast_time(t) for t, a in pairs[first + 1:] if (a or 0) <= 0), NO_PRECIP)
    return start, end


def precipitation_text(current, rain, showers, snowfall):
    """Что идёт сейчас: по коду погоды, а без него - по количеству дождя, ливня и снега."""
    code = _number(current.get("weather_code"))
    if code is not None:
        return PRECIP_BY_CODE.get(int(code), NO_PRECIP_TEXT)
    if snowfall and (rain or showers):
        return "Идёт дождь со снегом"
    if snowfall:
        return "Идёт снег"
    if showers:
        return "Идёт ливень"
    if rain:
        return "Идёт дождь"
    return NO_PRECIP_TEXT


def parse(data, now=None):
    """Ячейки устройства по ответу Open-Meteo. Нечисловые поля не трогаются (их нет в результате)."""
    current = (data or {}).get("current")
    if not isinstance(current, dict):
        raise ValueError("нет поля current в ответе Open-Meteo")
    cells = {}
    for name, key, factor in (("OutdoorTemp", "temperature_2m", 1), ("OutdoorHumidity", "relative_humidity_2m", 1),
                              ("OutdoorPressure", "pressure_msl", HPA_TO_MMHG), ("OutdoorWindSpeed", "wind_speed_10m", 1)):
        value = _number(current.get(key))
        if value is not None:
            cells[name] = round(value * factor, 1)
    for name, key in (("RainNow", "rain"), ("ShowersNow", "showers"), ("SnowfallNow", "snowfall")):
        cells[name] = (_number(current.get(key)) or 0) > 0
    cells["PrecipNow"] = precipitation_text(current, cells["RainNow"], cells["ShowersNow"], cells["SnowfallNow"])
    cells["PrecipStart"], cells["PrecipEnd"] = precipitation_window(data.get("minutely_15"), cells["RainNow"] or cells["ShowersNow"] or cells["SnowfallNow"])
    cells["WeatherOk"] = True
    cells["LastUpdate"] = time.strftime("%H:%M %d/%m/%Y", time.localtime(now))
    return cells


def fetch(address, proxy=None, run=subprocess.run):
    """Текст ответа или None. Сначала напрямую, затем через прокси, если он задан."""
    attempts = [["curl", "-s", "--connect-timeout", str(CONNECT_TIMEOUT_S), "--max-time", str(CURL_TIMEOUT_S), address]]
    if proxy:
        attempts.append(["curl", "-s", "--max-time", str(CURL_TIMEOUT_S), "-x", proxy, address])
    for i, args in enumerate(attempts):
        try:
            res = run(args, capture_output=True, text=True, timeout=CURL_TIMEOUT_S + 5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if res.returncode == 0 and res.stdout:
            if i:
                log.info("погода получена через прокси")
            return res.stdout
    return None


def format_cell(kind, precision, value):
    if kind == "switch":
        return "1" if value else "0"
    if kind == "text":
        return str(value)
    return f"{value:.{1 if precision and precision < 1 else 0}f}"


class WeatherService(threading.Thread):
    """Раз в WEATHER_INTERVAL_MIN минут обновляет устройство погоды. Ошибка сети сбрасывает только WeatherOk."""

    def __init__(self, publish, params, proxy, stop):
        super().__init__(daemon=True)
        self.publish, self.params, self.proxy, self.stop = publish, params, proxy, stop
        self.published_meta = False
        self.last_cells = {}
        self.last_temp, self.last_ok_at = None, 0.0

    def outdoor_temp(self, now=None):
        """Наружная температура для логики: только если последний запрос удался и ему не больше часа."""
        now = time.time() if now is None else now
        return self.last_temp if self.last_temp is not None and now - self.last_ok_at <= OUTDOOR_FRESH_S else None

    def publish_meta(self):
        self.publish(f"/devices/{DEVICE}/meta/name", TITLE, True)
        self.publish(f"/devices/{DEVICE}/meta", json.dumps({"driver": "wb-winecellar", "title": {"ru": TITLE}}, ensure_ascii=False), True)
        for name, (order, kind, units, precision, title) in CELLS.items():
            meta = {"type": kind, "readonly": True, "order": order, "title": {"ru": title}}
            if units:
                meta["units"] = units
            if precision:
                meta["precision"] = precision
            self.publish(f"/devices/{DEVICE}/controls/{name}/meta", json.dumps(meta, ensure_ascii=False), True)
        self.published_meta = True

    def update(self):
        if not self.published_meta:
            self.publish_meta()
        p = self.params()
        if not (p["WEATHER_LAT"] or p["WEATHER_LON"]):
            return {}  # координаты не заданы: устройство есть, данных нет
        text = fetch(url(p["WEATHER_LAT"], p["WEATHER_LON"]), self.proxy())
        try:
            if text is None:
                raise ValueError("сайт погоды не отвечает ни напрямую, ни через прокси")
            cells = parse(json.loads(text))
            if "OutdoorTemp" in cells:
                self.last_temp, self.last_ok_at = cells["OutdoorTemp"], time.time()
        except ValueError as exc:
            log.warning("погода не обновлена: %s", exc)
            cells = {"WeatherOk": False}
            self.last_temp = None
        self.last_cells = {**self.last_cells, **cells}
        self.publish_cells(cells)
        return cells

    def publish_cells(self, cells):
        for name, value in cells.items():
            _order, kind, _units, precision, _title = CELLS[name]
            self.publish(f"/devices/{DEVICE}/controls/{name}", format_cell(kind, precision, value), True)

    def republish(self):
        """Брокер перезапустился без сохранения retained: вернуть описание и последние значения, не дожидаясь запроса погоды."""
        self.publish_meta()
        self.publish_cells(self.last_cells)

    def run(self):
        while not self.stop.is_set():
            try:
                self.update()
            except Exception:  # noqa: BLE001 - поток погоды не должен падать и уносить с собой ничего
                log.exception("ошибка обновления погоды")
            self.stop.wait(self.params()["WEATHER_INTERVAL_MIN"] * 60)
