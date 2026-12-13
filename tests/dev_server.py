"""Страница на компьютере разработчика: текущие значения записаны заранее, история придуманная или из экспорта.

python tests/dev_server.py [hist.csv.gz | -] [порт]      пароль Параметров: test
Экспорт: channel,секунды,value (см. выгрузку из data.db). Без него - неделя придуманной истории.
"""
import gzip
import json
import math
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wine_cellar import web  # noqa: E402

CHANNELS = {1359: "RoomTemp", 1354: "RoomHum", 1339: "EvapTemp", 1363: "SupplyTemp", 1350: "IntakeTemp", 1352: "OutdoorUnit",
            1366: "ValveRelay", 1345: "HeaterRelay", 1351: "NozzlesRelay", 1342: "FanRelay", 1374: "ExhaustRelay", 1353: "RoomCO2",
            1367: "TargetTemp", 1365: "TargetHum", 1371: "TempHysteresis", 1370: "HumHysteresis", 1337: "Crankcase"}
STATE = {"RoomTemp": "12.3", "RoomHum": "68", "RoomDewPoint": "6.6", "RoomCO2": "448", "RoomVOC": "52", "IntakeTemp": "13.8", "SupplyTemp": "13.4",
         "EvapTemp": "11", "CondenserTemp": "13.4", "TargetTemp": "12", "TempHysteresis": "0.5", "TargetHum": "70", "HumHysteresis": "2",
         "SystemEnabled": "1", "OutdoorUnit": "0", "ValveRelay": "0", "FanRelay": "1", "Fan010": "100", "NozzlesRelay": "1", "HeaterRelay": "0",
         "ExhaustRelay": "0", "Crankcase": "0", "Humidifying": "1", "CoolingActive": "0", "HeatingActive": "0", "Dehumidifying": "0"}


class FakeLive:
    driver = None

    def publish_setting(self, name, value):
        STATE[name] = ("1" if value else "0") if isinstance(value, bool) else f"{value:g}"

    @staticmethod
    def devices_snapshot():
        """Шина как на контроллере погреба: для меню «Устройства»."""
        from tests.test_devices import BUS
        bus = {d: {"title": v["title"], "controls": dict(v["controls"])} for d, v in BUS.items()}
        temp = {"type": "value", "units": "deg C", "readonly": True}
        bus["wb-mai6_2"] = {"title": "Датчики температуры установки", "controls": {
            "IN 1 P Temperature": {"meta": {**temp, "title": {"en": "Температура конденсатора"}}, "value": "13.4"},
            "IN 3 Temperature": {"meta": {**temp, "title": {"en": "Температура испарителя"}}, "value": "11.0"}}}
        bus["HTE.Vx-RS485_2"] = {"title": "Воздух забираемый из помещения", "controls": {
            "air_temperature": {"meta": temp, "value": "13.8"},
            "relative_humidity": {"meta": {"type": "value", "units": "%", "readonly": True, "title": {"en": "Relative Humidity"}}, "value": "66"},
            "dew_point_temperature": {"meta": temp, "value": "7.4"}}}
        bus["HTE.Vx-RS485_1"]["controls"]["dew_point_temperature"] = {"meta": temp, "value": "7.0"}
        bus["wb-mr3_230"]["controls"]["K3"] = {"meta": {"type": "switch", "readonly": False}, "value": "0"}
        bus["wb-mr6cu_13"] = {"title": "Блок основных реле", "controls": {
            f"K{n}": {"meta": {"type": "switch", "readonly": False}, "value": "0"} for n in range(1, 7)}}
        return bus

    def snapshot(self):
        return {"connected": True, "values": STATE, "age_s": 2, "weather": {"OutdoorTemp": "1.4", "OutdoorHumidity": "97", "RainNow": "0", "ShowersNow": "0", "SnowfallNow": "0", "PrecipNow": "нет", "PrecipStart": "00:15 04/11/2026", "PrecipEnd": "03:15 04/11/2026", "WeatherOk": "1", "LastUpdate": "22:35 03/11/2026"}}


def build(path, csv_gz):
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE channels (int_id INTEGER PRIMARY KEY, device TEXT, control TEXT);
        CREATE TABLE data (channel INTEGER, value TEXT, timestamp INTEGER, max TEXT, min TEXT);
        CREATE INDEX i ON data(channel, timestamp);""")
    db.executemany("INSERT INTO channels VALUES (?,?,?)", [(k, web.CTRL, v) for k, v in CHANNELS.items()])
    with gzip.open(csv_gz, "rt") as f:
        rows = ((int(c), v.strip().strip('"'), int(t) * 1000) for c, t, v in (l.split(",") for l in f if l.count(",") == 2) if int(c) in CHANNELS)
        db.executemany("INSERT INTO data (channel,value,timestamp) VALUES (?,?,?)", rows)
    db.commit()
    last = db.execute("SELECT MAX(timestamp) FROM data").fetchone()[0]
    db.close()
    return last


def synthetic(path, until_s=1796000000, days=7):
    """Неделя работы: охлаждение циклами, увлажнение форсунками. Шаг минута."""
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE channels (int_id INTEGER PRIMARY KEY, device TEXT, control TEXT);
        CREATE TABLE data (channel INTEGER, value TEXT, timestamp INTEGER, max TEXT, min TEXT);
        CREATE INDEX i ON data(channel, timestamp);""")
    ids = {v: k for k, v in CHANNELS.items()}
    db.executemany("INSERT INTO channels VALUES (?,?,?)", [(k, web.CTRL, v) for k, v in CHANNELS.items()])
    temp, hum, cooling, wet = 12.2, 69.0, False, False
    rows = []
    for t in range(until_s - days * 86400, until_s + 1, 60):
        outside = 8 * math.sin(2 * math.pi * (t % 86400) / 86400)
        temp += (0.004 + 0.0004 * outside) - (0.03 if cooling else 0)
        hum += (-0.12 if cooling else -0.01) + (0.25 if wet else 0)
        cooling = temp > 12.5 or (cooling and temp > 11.6)
        wet = hum < 68 or (wet and hum < 71)
        values = {"RoomTemp": round(temp, 2), "RoomHum": round(hum, 1), "EvapTemp": 4.5 if cooling else round(temp - 0.5, 1),
                  "SupplyTemp": round(temp - (3 if cooling else 0.3), 1), "IntakeTemp": round(temp + 0.6, 1),
                  "OutdoorUnit": int(cooling), "ValveRelay": int(cooling), "FanRelay": 1, "NozzlesRelay": int(wet),
                  "HeaterRelay": 0, "ExhaustRelay": 0, "Crankcase": 0, "RoomCO2": round(450 + 30 * math.sin(t / 5000)),
                  "TargetTemp": 12, "TargetHum": 70, "TempHysteresis": 0.5, "HumHysteresis": 2}
        rows += [(ids[k], str(v), t * 1000) for k, v in values.items()]
    db.executemany("INSERT INTO data (channel,value,timestamp) VALUES (?,?,?)", rows)
    db.commit()
    db.close()


def main():
    source = sys.argv[1] if len(sys.argv) > 1 else "-"
    tmp = os.path.join(tempfile.gettempdir(), "winecellar_dev_synthetic.db" if source == "-" else "winecellar_dev_history.db")
    if not os.path.exists(tmp):
        synthetic(tmp) if source == "-" else build(tmp, source)
    if not os.path.exists(tmp + ".settings.json"):
        from tests.example import MAPPING
        with open(tmp + ".settings.json", "w", encoding="utf-8") as f:
            json.dump({"devices": MAPPING}, f, ensure_ascii=False)
    db = sqlite3.connect(tmp)
    last = db.execute("SELECT MAX(timestamp) FROM data").fetchone()[0]
    db.close()
    port = int(sys.argv[2]) if len(sys.argv) > 2 else web.PORT
    web.serve(web.App(FakeLive(), admin_check=lambda password: password == "test", history_db=tmp, clock=lambda: last, links=web.LinkStore(tmp + ".links.json"), settings=web.SettingsStore(tmp + ".settings.json")), port).serve_forever()


if __name__ == "__main__":
    main()
