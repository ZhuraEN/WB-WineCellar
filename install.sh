#!/bin/bash
# Установка и обновление климат-контроля винного погреба на контроллере Wiren Board.
#
#   curl -fsSL https://raw.githubusercontent.com/ZhuraEN/WB-WineCellar/main/install.sh | bash
#
# Повторный запуск обновляет программу; настройки (settings.json), ссылки и состояние остаются.
# Переменные окружения:
#   WINE_CELLAR_REPO=<владелец>/<репозиторий>  откуда скачивать (по умолчанию ниже)
#   WINE_CELLAR_REF=main                       ветка или тег
#   WINE_CELLAR_DIR=/mnt/data/wb-winecellar    папка программы и настроек
#   WINE_CELLAR_WEB_PORT=7120                  внутренний порт страницы (меню слушает на порт+20000),
#                                              гостевые ссылки - на следующем порту
#   WINE_CELLAR_FORCE=1                        не ждать паузы компрессора при обновлении
set -euo pipefail

REPO="${WINE_CELLAR_REPO:-ZhuraEN/WB-WineCellar}"
REF="${WINE_CELLAR_REF:-main}"
NAME="wb-winecellar"
CONTROL_UNIT="/etc/systemd/system/${NAME}.service"
WEB_UNIT="/etc/systemd/system/${NAME}-web.service"
GATES_DIR="/etc/wb-homeui/gates.d"
GATE_FILE="${GATES_DIR}/${NAME}.json"
VIEW_GATE_FILE="${GATES_DIR}/${NAME}-view.json"
# Прежние имена (до 1.0.0): служб и пунктов меню. При обновлении заменяются новыми.
OLD_CONTROL_UNIT="/etc/systemd/system/wine-cellar-control.service"
OLD_WEB_UNIT="/etc/systemd/system/wine-cellar-web.service"
OLD_GATE_FILE="${GATES_DIR}/wine-cellar.json"
OLD_VIEW_GATE_FILE="${GATES_DIR}/wine-cellar-view.json"
DEVICE="/devices/wine_cellar/controls"

say()  { printf '\033[1;33m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;31m!!\033[0m %s\n' "$*" >&2; }
die()  { warn "$*"; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Запустите под root"

if [ -n "${WINE_CELLAR_DIR:-}" ]; then DIR="$WINE_CELLAR_DIR"
elif grep -qs '^WorkingDirectory=' "$CONTROL_UNIT"; then
    DIR="$(sed -n 's/^WorkingDirectory=//p' "$CONTROL_UNIT" | head -n1)"
elif grep -qs '^WorkingDirectory=' "$OLD_CONTROL_UNIT"; then
    DIR="$(sed -n 's/^WorkingDirectory=//p' "$OLD_CONTROL_UNIT" | head -n1)"
elif [ -d /mnt/data ]; then DIR="/mnt/data/wb-winecellar"     # переживает обновление прошивки
else DIR="/opt/wb-winecellar"; fi

# ---- исходники: эта копия или свежая загрузка с GitHub ---------------------------
SRC=""
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$SELF_DIR" ] && [ -f "$SELF_DIR/wine_cellar/service.py" ]; then
    SRC="$SELF_DIR"
else
    TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
    say "Загружаю ${REPO}@${REF}"
    curl -fsSL "https://codeload.github.com/${REPO}/tar.gz/${REF}" | tar -xz -C "$TMP" \
        || die "Загрузка не удалась"
    SRC="$(find "$TMP" -mindepth 1 -maxdepth 1 -type d | head -n1)"
    [ -f "$SRC/wine_cellar/service.py" ] || die "Неожиданное содержимое архива"
fi
VER="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$SRC/wine_cellar/__init__.py")"

# ---- Python и MQTT -------------------------------------------------------------
command -v python3 >/dev/null || die "Не найден python3"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
    || die "Нужен Python 3.11 или новее (сейчас $(python3 -V 2>&1))"
for tool in mosquitto_pub mosquitto_sub curl; do
    command -v "$tool" >/dev/null || die "Не найден $tool"
done
paho_ok() { "$1" -c 'import paho.mqtt.client as m; m.CallbackAPIVersion' 2>/dev/null; }
if paho_ok python3; then
    PYTHON="$(command -v python3)"
else
    # В прошивке библиотека paho-mqtt старше 2.0: ставим свою в отдельное окружение.
    if ! python3 -c 'import ensurepip, venv' 2>/dev/null; then
        say "Устанавливаю python3-venv"
        apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv
    fi
    [ -x "$DIR/venv/bin/python3" ] || { say "Создаю виртуальное окружение"; mkdir -p "$DIR"; python3 -m venv "$DIR/venv"; }
    say "Устанавливаю paho-mqtt"
    "$DIR/venv/bin/pip" install -q --disable-pip-version-check --upgrade -r "$SRC/requirements.txt"
    PYTHON="$DIR/venv/bin/python3"
    paho_ok "$PYTHON" || die "Не удалось установить paho-mqtt 2.x"
fi

# ---- порты: уже выбранные сохраняются ------------------------------------------
port_busy() { ss -ltnH 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$1\$"; }
# Чтение из файлов, которых может не быть: отсутствие файла - пустая строка, а не выход по set -e.
unit_env() { [ -f "$2" ] && sed -n "s/^Environment=$1=//p" "$2" | head -n1 || true; }
gate_port() { [ -f "$1" ] && sed -n 's/.*"internalPort"[^0-9]*\([0-9]*\).*/\1/p' "$1" | head -n1 || true; }
PORT="${WINE_CELLAR_WEB_PORT:-}"
for unit in "$WEB_UNIT" "$OLD_WEB_UNIT"; do
    [ -n "$PORT" ] || PORT="$(unit_env WINE_CELLAR_WEB_PORT "$unit")"
done
[ -n "$PORT" ] || PORT="$(gate_port "$GATE_FILE")"
[ -n "$PORT" ] || PORT="$(gate_port "$OLD_GATE_FILE")"
VIEWPORT=""
if [ -z "${WINE_CELLAR_WEB_PORT:-}" ]; then
    for unit in "$WEB_UNIT" "$OLD_WEB_UNIT"; do
        [ -n "$VIEWPORT" ] || VIEWPORT="$(unit_env WINE_CELLAR_VIEW_PORT "$unit")"
    done
    [ -n "$VIEWPORT" ] || VIEWPORT="$(gate_port "$VIEW_GATE_FILE")"
    [ -n "$VIEWPORT" ] || VIEWPORT="$(gate_port "$OLD_VIEW_GATE_FILE")"
fi
if [ -z "$PORT" ]; then
    PORT=7120
    while port_busy "$PORT" || port_busy "$((PORT + 1))" || port_busy "$((PORT + 20000))" || port_busy "$((PORT + 20001))"; do
        PORT=$((PORT + 2))
    done
fi
[ -n "$VIEWPORT" ] || VIEWPORT=$((PORT + 1))

# ---- обновление: перезапуск только в паузе компрессора --------------------------
UPGRADE=0; [ -d "$DIR/wine_cellar" ] && UPGRADE=1
if [ "$UPGRADE" = 1 ] && [ "${WINE_CELLAR_FORCE:-0}" != 1 ] \
   && { systemctl is-active --quiet "$NAME" || systemctl is-active --quiet wine-cellar-control; }; then
    # До 1.0.0 устройство называлось WineCellar_Baseline_Controller.
    running() {
        local d
        for d in "$DEVICE" /devices/WineCellar_Baseline_Controller/controls; do
            [ "$(mosquitto_sub -C 1 -W 3 -t "$d/OutdoorUnit" 2>/dev/null)" = "1" ] && return 0
        done
        return 1
    }
    if running; then
        say "Компрессор работает: жду паузы, чтобы не прерывать цикл (до 40 минут; WINE_CELLAR_FORCE=1 - не ждать)"
        for _ in $(seq 1 240); do running || break; sleep 10; done
        running && die "Компрессор так и не остановился, обновление отложено"
    fi
fi

# ---- файлы ---------------------------------------------------------------------
say "Устанавливаю ${NAME} ${VER} в $DIR"
mkdir -p "$DIR/packaging"
rm -rf "$DIR/wine_cellar.new"
cp -r "$SRC/wine_cellar" "$DIR/wine_cellar.new"
find "$DIR/wine_cellar.new" -name '__pycache__' -prune -exec rm -rf {} +
cp "$SRC/packaging/wb-winecellar-safe-stop.sh" "$DIR/packaging/"
cp "$SRC/install.sh" "$SRC/uninstall.sh" "$SRC/requirements.txt" "$DIR/"
chmod +x "$DIR/install.sh" "$DIR/uninstall.sh"
rm -rf "$DIR/wine_cellar.old"; [ -d "$DIR/wine_cellar" ] && mv "$DIR/wine_cellar" "$DIR/wine_cellar.old"
mv "$DIR/wine_cellar.new" "$DIR/wine_cellar"
rm -rf "$DIR/wine_cellar.old"

# ---- systemd -------------------------------------------------------------------
render() {
    sed -e "s|@DIR@|$DIR|g" -e "s|@PYTHON@|$PYTHON|g" -e "s|@PORT@|$PORT|g" -e "s|@VIEWPORT@|$VIEWPORT|g" \
        -e "s|@EXTPORT@|$((PORT + 20000))|g" -e "s|@VIEWEXTPORT@|$((VIEWPORT + 20000))|g" "$1"
}
# Прежние службы останавливаются до запуска новых: у реле не должно быть двух владельцев.
# Их остановка запускает прежний скрипт безопасной остановки, он выключает реле.
if [ -f "$OLD_CONTROL_UNIT" ] || [ -f "$OLD_WEB_UNIT" ]; then
    say "Заменяю прежние службы wine-cellar-control и wine-cellar-web"
    systemctl disable --now wine-cellar-control wine-cellar-web >/dev/null 2>&1 || true
    rm -f "$OLD_CONTROL_UNIT" "$OLD_WEB_UNIT" "$DIR/packaging/wine-cellar-safe-stop.sh"
fi
render "$SRC/packaging/wb-winecellar.service.in" > "$CONTROL_UNIT.new" && mv "$CONTROL_UNIT.new" "$CONTROL_UNIT"
render "$SRC/packaging/wb-winecellar-web.service.in" > "$WEB_UNIT.new" && mv "$WEB_UNIT.new" "$WEB_UNIT"
systemctl daemon-reload
systemctl enable "$NAME" "${NAME}-web" >/dev/null 2>&1

# ---- пункт меню и гостевые ссылки (homeui gates) ---------------------------------
GATE_OK=0
if [ -d "$GATES_DIR" ] && systemctl list-unit-files wb-homeui-backend.service >/dev/null 2>&1; then
    changed=0
    for old in "$OLD_GATE_FILE" "$OLD_VIEW_GATE_FILE"; do
        [ -f "$old" ] && { rm -f "$old"; changed=1; }
    done
    for pair in "wb-winecellar.gate.json.in:$GATE_FILE" "wb-winecellar-view.gate.json.in:$VIEW_GATE_FILE"; do
        render "$SRC/packaging/${pair%%:*}" > "${pair#*:}.new"
        if cmp -s "${pair#*:}.new" "${pair#*:}" 2>/dev/null; then rm -f "${pair#*:}.new"
        else mv "${pair#*:}.new" "${pair#*:}"; changed=1; fi
    done
    if [ "$changed" = 1 ]; then
        say "Добавляю страницу в меню Интеграции"
        systemctl restart wb-homeui-backend || warn "wb-homeui-backend не перезапустился"
    fi
    GATE_OK=1
else
    warn "В этой прошивке нет homeui gates: страница доступна только на 127.0.0.1:${PORT}."
    warn "Откройте её через SSH-туннель: ssh -L ${PORT}:127.0.0.1:${PORT} root@<контроллер>"
fi

systemctl restart "$NAME" "${NAME}-web"
sleep 3
systemctl is-active --quiet "${NAME}-web" || { journalctl -u "${NAME}-web" -n 30 --no-pager; die "Страница не запустилась"; }
systemctl is-active --quiet "$NAME" || { journalctl -u "$NAME" -n 30 --no-pager; die "Управление не запустилось"; }

say "${NAME} ${VER} работает"
if [ "$GATE_OK" = 1 ]; then
    say "Страница: Интеграции → Винный погреб  (или http://<контроллер>:$((PORT + 20000))/)"
fi
if [ "$UPGRADE" = 0 ]; then
    say "Дальше: Параметры → Устройства - выберите датчики и реле. Пока обязательные не выбраны, управление не ведётся."
fi
