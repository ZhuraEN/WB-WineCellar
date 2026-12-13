"""Проверка настоящего сервиса на отдельном брокере, на контроллере. С реальными реле не связан.

Поднимает свой mosquitto на порту 18830 и изображает драйвер реле и датчики. Сервис запускается через systemd
с настоящими перезапуском, сторожевым таймером и скриптом защиты, но с адресом этого брокера.
python3 tests/integration_broker.py /mnt/data/wb-winecellar
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

import paho.mqtt.client as mqtt

APP = sys.argv[1]
PORT = 18830
UNIT = "wb-winecellar-itest"
assert PORT != 1883
DEV = "wine_cellar"
RELAYS = {"comp": ("wb-mr3_230", "K1"), "heat": ("wb-mr3_230", "K2"), "exh": ("wb-mr3_230", "K3"), "crank": ("wb-mr6cu_13", "K1"), "hum": ("wb-mr6cu_13", "K2"), "valve": ("wb-mr6cu_13", "K3"), "fan": ("wb-mr6cu_13", "K4")}
FAN = ("wb-mao4_9", "Channel 1 Dimming Level")
results = []


def check(name, ok, extra=""):
    results.append(ok)
    print(("OK   " if ok else "FAIL ") + name + (f"  [{extra}]" if extra != "" else ""), flush=True)


tmp = tempfile.mkdtemp(prefix="wc-itest-")
conf = os.path.join(tmp, "m.conf")
open(conf, "w").write(f"listener {PORT} 127.0.0.1\nallow_anonymous true\npersistence false\n")
broker = subprocess.Popen(["mosquitto", "-c", conf], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1)
values, commands = {}, []


def topic(pair):
    return f"/devices/{pair[0]}/controls/{pair[1]}"


def on_message(c, _u, m):
    text = m.payload.decode()
    if m.topic.endswith("/on") and DEV not in m.topic:
        commands.append((m.topic, text))
        c.publish(m.topic[:-3], text, retain=True)  # драйвер выполнил команду
    values[m.topic] = text


cl = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="itest-driver")
cl.on_message = on_message
cl.connect("127.0.0.1", PORT)
cl.subscribe("/devices/#")
cl.loop_start()


def set_sensor(pair, value):
    cl.publish(topic(pair), str(value), retain=True)


ROOM = ("wb-msw-v4_50", "Temperature")
EVAP = ("wb-mai6_2", "IN 3 Temperature")
for pair, value in [(ROOM, 12.2), (("wb-msw-v4_50", "Humidity"), 70), (("wb-msw-v4_50", "Dew Point"), 7), (("wb-msw-v4_50", "CO2"), 450), (("wb-msw-v4_50", "Air Quality (VOC)"), 50), (EVAP, 11),
                    (("wb-mai6_2", "IN 1 P Temperature"), 13), (("HTE.Vx-RS485_1", "air_temperature"), 13), (("HTE.Vx-RS485_1", "relative_humidity"), 70), (("HTE.Vx-RS485_1", "dew_point_temperature"), 8),
                    (("HTE.Vx-RS485_2", "air_temperature"), 13), (("HTE.Vx-RS485_2", "relative_humidity"), 66), (("HTE.Vx-RS485_2", "dew_point_temperature"), 7), (("wb-gpio", "W1_IN"), 1), (FAN, 0)]:
    set_sensor(pair, value)
for pair in RELAYS.values():
    set_sensor(pair, 0)
cl.publish(f"/devices/{DEV}/controls/TargetTemp", "12.0", retain=True)
cl.publish(f"/devices/{DEV}/controls/TargetHum", "70", retain=True)
cl.publish(f"/devices/{DEV}/controls/TempHysteresis", "0.5", retain=True)
cl.publish(f"/devices/{DEV}/controls/HumHysteresis", "2", retain=True)
cl.publish(f"/devices/{DEV}/controls/SystemEnabled", "1", retain=True)
time.sleep(1)


def relay(name):
    return values.get(topic(RELAYS[name]))


def cell(name):
    return values.get(f"/devices/{DEV}/controls/{name}")


def wait(cond, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.5)
    return False


env = {"WINE_CELLAR_MQTT_PORT": str(PORT), "WINE_CELLAR_STATE": os.path.join(tmp, "state.json"),
       "WINE_CELLAR_SETTINGS": os.path.join(tmp, "settings.json"), "WINE_CELLAR_HISTORY_DB": os.path.join(tmp, "none.db"), "PYTHONUNBUFFERED": "1"}
args = ["systemd-run", f"--unit={UNIT}", "--collect", f"--working-directory={APP}", "--property=Type=notify", "--property=NotifyAccess=main", "--property=WatchdogSec=12",
        "--property=Restart=always", "--property=RestartSec=3", "--property=TimeoutStopSec=5", f"--property=ExecStopPost=/bin/sh {APP}/packaging/wb-winecellar-safe-stop.sh"]
args += [f"--setenv={k}={v}" for k, v in env.items()] + ["/usr/bin/python3", "-m", "wine_cellar.service"]


def main_pid():
    return int(subprocess.check_output(["systemctl", "show", UNIT, "-p", "MainPID", "--value"], text=True).strip() or 0)


def stop_unit():
    subprocess.run(["systemctl", "stop", UNIT], check=False)


try:
    subprocess.run(args, check=True)
    check("сервис взял устройство", wait(lambda: values.get(f"/devices/{DEV}/meta/driver") == "wb-winecellar", 30))
    check("уставки подхвачены от прежнего контроллера", values.get(f"/devices/{DEV}/controls/TargetTemp") in ("12.0", "12"), cell("TargetTemp"))
    check("в простое компрессор стоит", wait(lambda: (cell("Status") or "").endswith("ОЖИДАНИЕ"), 15) and relay("comp") == "0", cell("Status"))
    meta = values.get(f"/devices/{DEV}/controls/RoomTemp/meta")
    check("описание контрола опубликовано", bool(meta) and json.loads(meta)["readonly"] is True)

    set_sensor(ROOM, 12.8)
    set_sensor(EVAP, 7)
    check("при 12,8 °C компрессор запущен", wait(lambda: relay("comp") == "1", 15))
    check("клапан открыт после задержки", wait(lambda: relay("valve") == "1", 45) and relay("fan") == "1")

    cl.publish(f"/devices/{DEV}/controls/TargetTemp/on", "99")
    time.sleep(7)
    check("неверная уставка не принята", float(cell("TargetTemp")) == 12.0, cell("TargetTemp"))
    cl.publish(f"/devices/{DEV}/controls/TargetTemp/on", "12.5")
    check("верная уставка принята", wait(lambda: cell("TargetTemp") == "12.5", 10), cell("TargetTemp"))
    cl.publish(f"/devices/{DEV}/controls/TargetTemp/on", "12.0")
    wait(lambda: cell("TargetTemp") == "12.0", 10)

    pid = main_pid()
    os.kill(pid, signal.SIGKILL)
    check("после kill защита выключила компрессор и клапан", wait(lambda: relay("comp") == "0" and relay("valve") == "0", 10))
    check("вентилятор защита не трогала", relay("fan") == "1")
    check("сервис перезапущен", wait(lambda: main_pid() not in (0, pid), 20))
    time.sleep(12)
    check("пауза простоя соблюдена, компрессор не запущен сразу", relay("comp") == "0", cell("Status"))
    state = json.load(open(env["WINE_CELLAR_STATE"]))
    check("уставка сохранилась после перезапуска", state["settings"]["TargetTemp"] == 12.0)

    set_sensor(ROOM, 12.2)
    pid = main_pid()
    set_sensor(RELAYS["hum"], 1)  # что-то осталось включено перед зависанием
    time.sleep(1)
    os.kill(pid, signal.SIGSTOP)
    start = time.time()
    hung_ok = wait(lambda: main_pid() not in (0, pid), 40)
    check("зависший сервис убит сторожевым таймером", hung_ok, f"{time.time() - start:.0f} с")
    check("защита сработала и при зависании", relay("hum") == "0" and relay("comp") == "0")

    commands.clear()
    wait(lambda: False, 12)
    set_sensor(RELAYS["comp"], 1)
    check("чужое состояние реле исправляется по прочитанному значению", wait(lambda: relay("comp") == "0", 12))
finally:
    stop_unit()
    cl.loop_stop()
    cl.disconnect()
    broker.terminate()
print(f"ИТОГО: {sum(results)} из {len(results)}")
sys.exit(0 if all(results) else 1)
