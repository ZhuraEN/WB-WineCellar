#!/bin/sh
# Запускается systemd после любой остановки сервиса управления: реле не должны оставаться без присмотра.
# Выключает клапан охлаждения, питание ККБ, нагреватель и форсунки увлажнения - те, что назначены
# в меню «Устройства» (devices.SAFE_STOP). Вентилятор, вытяжку и подогрев картера не трогает.
HOST="${WINE_CELLAR_MQTT_HOST:-127.0.0.1}"
PORT="${WINE_CELLAR_MQTT_PORT:-1883}"
APP="$(dirname "$0")/.."

TOPICS="$(cd "$APP" && python3 -m wine_cellar.devices safe-stop)" || {
    echo "safe-stop: назначения устройств не прочитаны, реле не выключены"
    exit 0
}
# Имена каналов бывают с пробелами: строка - «топик<TAB>что это».
TAB="$(printf '\t')"
echo "$TOPICS" | while IFS="$TAB" read -r topic title; do
    [ -n "$topic" ] || continue
    mosquitto_pub -h "$HOST" -p "$PORT" -t "$topic" -m 0 && echo "safe-stop: выключено: $title" \
        || echo "safe-stop: не удалось выключить: $title ($topic)"
done
exit 0
