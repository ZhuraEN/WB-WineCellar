#!/bin/bash
# Удаляет климат-контроль погреба. Настройки (settings.json, ссылки, фон) остаются, если не указать --purge.
# При остановке службы управления клапан, питание ККБ, нагреватель и форсунки выключаются.
set -euo pipefail
NAME="wb-winecellar"
CONTROL_UNIT="/etc/systemd/system/${NAME}.service"
WEB_UNIT="/etc/systemd/system/${NAME}-web.service"
GATES=("/etc/wb-homeui/gates.d/${NAME}.json" "/etc/wb-homeui/gates.d/${NAME}-view.json")
PURGE=0; [ "${1:-}" = "--purge" ] && PURGE=1

[ "$(id -u)" -eq 0 ] || { echo "Запустите под root" >&2; exit 1; }

DIR=""
[ -f "$CONTROL_UNIT" ] && DIR="$(sed -n 's/^WorkingDirectory=//p' "$CONTROL_UNIT" | head -n1)"
[ -n "$DIR" ] || DIR="/mnt/data/wb-winecellar"

systemctl disable --now "$NAME" "${NAME}-web" 2>/dev/null || true
rm -f "$CONTROL_UNIT" "$WEB_UNIT"; systemctl daemon-reload

gate_removed=0
for g in "${GATES[@]}"; do [ -f "$g" ] && { rm -f "$g"; gate_removed=1; }; done
[ "$gate_removed" = 1 ] && { systemctl restart wb-homeui-backend 2>/dev/null || true; }

# Устройства погреба и погоды в MQTT: стираем сохранённые (retained) значения.
TOPICS="$(timeout 5 mosquitto_sub -W 3 -F '%t' -t '/devices/wine_cellar/#' \
          -t '/devices/wine_cellar_weather/#' 2>/dev/null | sort -u || true)"
printf '%s\n' "$TOPICS" | while IFS= read -r t; do
    [ -n "$t" ] && mosquitto_pub -r -n -t "$t" || true
done

rm -rf "$DIR/wine_cellar" "$DIR/venv" "$DIR/packaging" "$DIR/requirements.txt" "$DIR/install.sh"
if [ "$PURGE" = 1 ]; then rm -rf "$DIR"; echo "${NAME} удалён вместе с настройками"
else rm -f "$DIR/uninstall.sh"; echo "${NAME} удалён; настройки остались в $DIR (--purge - удалить и их)"; fi
