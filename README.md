# Gotham Qt

Часы в стиле Gotham и строка текущего трека Audacious.
Окно без рамки, на всех рабочих столах GNOME, **под** остальными окнами.

Под треком — полоска на всю ширину окна: клик или перетаскивание перематывает, наведение делает её толще.
Под полоской по центру — предыдущий, пауза и следующий; по краям время «прошло / всего».
Длинное название прокручивается, а не обрезается.

Плашка погоды: город, иконка, осадки и почасовая лента. После сна данные обновляются сразу; при ошибке повтор с нарастающей паузой.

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
./install.sh
```

Скрипт создаёт `.venv`, ставит зависимости, пишет user-unit и `.desktop`
с путями к этой копии репозитория, затем `enable --now`.
Без автозапуска: `./install.sh --no-start`.

Позиция и lock — в `~/.config/gotham-qt/` (при первом запуске подхватывается старый `~/.conky/gotham_qt.pos`).

## Запуск

```bash
.venv/bin/python gotham_qt.py
# или
systemctl --user status gotham-qt.service
```

## Лицензия

MIT — можно копировать, менять и использовать как угодно, с сохранением копирайта.
