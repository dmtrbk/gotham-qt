#!/usr/bin/env bash
# Установка Gotham Qt: venv, зависимости, systemd --user и автозапуск GNOME.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
VENV="$ROOT/.venv"
PYTHON="$VENV/bin/python"
PIP="$VENV/bin/pip"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
UNIT_DIR="$CONFIG_HOME/systemd/user"
AUTOSTART_DIR="$CONFIG_HOME/autostart"
CFG_DIR="$CONFIG_HOME/gotham-qt"
ENABLE_NOW=1

usage() {
  cat <<'EOF'
Usage: ./install.sh [--no-start]

  Создаёт .venv, ставит зависимости, пишет user-unit и .desktop
  с путями относительно каталога репозитория.

  --no-start   только установить unit/desktop, не enable --now
EOF
}

for arg in "$@"; do
  case "$arg" in
    -h|--help) usage; exit 0 ;;
    --no-start) ENABLE_NOW=0 ;;
    *) echo "Неизвестный аргумент: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

echo "==> Python venv"
if [[ ! -x "$PYTHON" ]]; then
  python3 -m venv "$VENV"
fi
"$PIP" install -q -U pip
"$PIP" install -q -r "$ROOT/requirements.txt"
"$PYTHON" -c "from PySide6.QtWidgets import QApplication" >/dev/null

mkdir -p "$CFG_DIR" "$UNIT_DIR" "$AUTOSTART_DIR"

echo "==> systemd --user ($UNIT_DIR/gotham-qt.service)"
cat >"$UNIT_DIR/gotham-qt.service" <<EOF
[Unit]
Description=Gotham Qt clock, weather and track
After=graphical-session.target

[Service]
Type=simple
WorkingDirectory=$ROOT
ExecStart=$PYTHON $ROOT/gotham_qt.py
Environment=DISPLAY=:0
Environment=WAYLAND_DISPLAY=wayland-0
Environment=QT_QPA_PLATFORM=xcb
Environment=XDG_RUNTIME_DIR=%t
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
EOF

echo "==> autostart ($AUTOSTART_DIR/gotham-qt.desktop)"
cat >"$AUTOSTART_DIR/gotham-qt.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Gotham Qt
Comment=Часы, погода и трек Audacious
Exec=$PYTHON $ROOT/gotham_qt.py
Hidden=false
NoDisplay=false
X-GNOME-Autostart-enabled=true
EOF

systemctl --user daemon-reload
if [[ "$ENABLE_NOW" -eq 1 ]]; then
  echo "==> enable --now gotham-qt.service"
  systemctl --user enable --now gotham-qt.service
  systemctl --user --no-pager --full status gotham-qt.service || true
else
  echo "==> unit установлен; запуск: systemctl --user enable --now gotham-qt.service"
fi

echo
echo "Готово."
echo "  конфиг:  $CFG_DIR"
echo "  запуск:  $PYTHON $ROOT/gotham_qt.py"
echo "  статус:  systemctl --user status gotham-qt.service"
