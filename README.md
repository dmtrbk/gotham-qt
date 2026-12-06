# Gotham Qt

Часы в стиле Gotham и строка текущего трека Audacious.
Окно без рамки, на всех рабочих столах GNOME, **под** остальными окнами.

Под треком — полоска прогресса (клик перематывает). По краям — короткие риски: предыдущий и следующий трек.

## Зависимости

- Python 3.11+
- [PySide6-Essentials](https://pypi.org/project/PySide6-Essentials/)
- шрифты: Impact, GE Inspira, Adwaita Sans
- для трека: [Audacious](https://audacious-media-player.org/) и `audtool`
- X11 / XWayland (флаги EWMH через libX11)

## Установка

```bash
git clone https://github.com/dmtrbk/gotham-qt.git ~/gotham-qt
cd ~/gotham-qt
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Позиция окна пишется в `~/.conky/gotham_qt.pos` после перетаскивания.

## Запуск

```bash
.venv/bin/python gotham_qt.py
```

Автозапуск GNOME: скопируй `gotham-qt.desktop` в `~/.config/autostart/`
и поправь пути к python/скрипту.

Или user-unit:

```bash
mkdir -p ~/.config/systemd/user
cp gotham-qt.service ~/.config/systemd/user/
# поправь ExecStart под свой путь
systemctl --user daemon-reload
systemctl --user enable --now gotham-qt.service
```

## Лицензия

MIT — можно копировать, менять и использовать как угодно, с сохранением копирайта.
