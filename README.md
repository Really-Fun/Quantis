<h1 align="center">
  <img src="docs/assets/readme/vinyl.webp" alt="Quantis" width="100%">
</h1>

<p align="center">
  <a href="https://github.com/Really-Fun/Quantis/releases/latest"><img src="docs/assets/readme/download.svg" alt="Скачать"></a>
  <a href="#установка"><img src="docs/assets/readme/install.svg" alt="Установить"></a>
  <a href="https://github.com/Really-Fun/Quantis/issues/new?template=bug_report.md"><img src="docs/assets/readme/report.svg" alt="Сообщить о проблеме"></a>
</p>

<p align="center">
  <a href="https://www.python.org/"><img src="docs/assets/readme/python.svg" alt="Python 3.13–3.14"></a>
  <a href="https://doc.qt.io/qtforpython-6/"><img src="docs/assets/readme/pyside.svg" alt="PySide6 6.11.1+"></a>
  <a href="LICENSE"><img src="docs/assets/readme/license.svg" alt="Лицензия GPL-3.0-only"></a>
</p>

![Один трек в четырёх темах Quantis. Слева направо — Тёмно-жёлтая, Светлая, Glass и Aurora.](docs/assets/readme/themes.png)

<p align="center">
  Собери в одном плейлисте оригинал из Яндекс Музыки, лайв с YouTube и ремикс с SoundCloud.
</p>

## <img src="docs/assets/readme/a1.svg" alt="" align="middle">Установка

Открой [последний релиз](https://github.com/Really-Fun/Quantis/releases/latest) и выбери файл в разделе **Assets**.

- **Windows x64.** Запусти установщик `Quantis-…-setup.exe`. Для запуска без установки распакуй `…-win64-portable.zip` и открой `Quantis.exe`. Если возникнут проблемы со звуком, попробуй сборку **Quantis-VLC**.
- **Linux x86-64.** Распакуй `…-linux-x86_64.tar.gz` и запусти `./Quantis/Quantis` из каталога распаковки.
- **Android 9+ на ARM64.** Открой `…-arm64-v8a.apk` на телефоне. Если потребуется, разреши установку из этого источника. [Мобильная версия](mobile/README.md) пока в бета-тестировании.

## <img src="docs/assets/readme/a2.svg" alt="" align="middle">С чего начать

Введи в поиске название трека или вставь ссылку. YouTube работает без входа.
Чтобы собрать свой плейлист на компьютере, открой меню трека и выбери **«Добавить в плейлист…»**.

- Запусти **радио по треку**, чтобы найти похожую музыку, или выбери настроение в **«Моей волне»**.
- Если у песни есть **синхронный текст**, нажми на нужную строку, чтобы перемотать трек к ней.
- Сохрани музыку **офлайн** перед поездкой. Треки появятся в разделе «Скачанные».
- Загляни в **статистику**, чтобы узнать, кого ты слушал чаще всего и сколько часов играл плеер.

Оформление на компьютере меняется в разделе **«Настройки» → «Тема»**. Кроме четырёх вариантов на скриншоте есть «Полночь», «Прозрачная», «Классическая» и «Редакционная».
Фоном можно сделать обложку альбома, свои обои или клип, который идёт синхронно с музыкой.

<details>
<summary><strong>Как подключить Яндекс Музыку и YouTube Music</strong></summary>

На компьютере открой **Аккаунты** (`Alt+M`). У каждого сервиса есть пошаговая инструкция.

- **Яндекс Музыка.** Для полных треков и персональной «Моей волны» подключи аккаунт с Плюсом. Quantis сохранит OAuth-токен в системном хранилище паролей.
- **YouTube Music.** Вставь заголовки запроса из браузера или содержимое файла `cookies.txt`.

Не публикуй токены и cookies в отчётах об ошибках и на скриншотах.

</details>

<details>
<summary><strong>Как перенести плейлист с YouTube</strong></summary>

1. В разделе **Аккаунты** войди в аккаунт Quantis. Он нужен для доступа к магазину плагинов.
2. Открой **Плагины**, перейди в **Магазин** и установи **«Импорт плейлистов»**.
3. В боковой панели открой **Импорт**, вставь ссылку и нажми **«Импортировать»**.

Плагин сохранит доступные треки в исходном порядке. Для радио YouTube он возьмёт до 100 треков из текущей подборки.

</details>

<details>
<summary><strong>Горячие клавиши на компьютере</strong></summary>

| Клавиши | Действие |
| --- | --- |
| `Пробел` | Воспроизведение или пауза |
| `←` / `→` | Предыдущий или следующий трек |
| `↑` / `↓` | Громче или тише |
| `L` | Добавить в любимые или убрать оттуда |
| `R` | Сменить режим повтора |
| `S` | Скрыть страницы, оставив шапку и плеер |
| `Alt+1` … `Alt+5` | Главная, поиск, библиотека, статистика, плагины |
| `Alt+M` / `Alt+S` | Аккаунты или настройки |

</details>

## <img src="docs/assets/readme/b1.svg" alt="" align="middle">Разработка

[Архитектура](docs/architecture.md) · [Интерфейс и события](docs/ui-map.md) · [Своя тема](docs/themes.md) · [Сборка](docs/build.md) · [Как помочь](.github/CONTRIBUTING.md)

<details>
<summary><strong>Запуск из исходников и проверки</strong></summary>

Для Windows и Linux нужны Python 3.13 или 3.14 и [Poetry](https://python-poetry.org/docs/#installation).
Инструкции для Android есть в [мобильном проекте](mobile/README.md).

```bash
git clone https://github.com/Really-Fun/Quantis.git
cd Quantis
poetry install --with dev
poetry run quantis
```

Для локальной проверки запусти те же команды, что и в [CI](.github/workflows/ci.yml). Они пропускают сетевые тесты.

```bash
poetry run pytest -m "not network" -q
poetry run ruff check src tests packaging
poetry run black --check src tests packaging
poetry run mypy
```

Для отладки без системных медиаклавиш задай переменную окружения `QUANTIS_ENABLE_ADAPTER=0`.

</details>

<details>
<summary><strong>Пример плагина</strong></summary>

Плагин для настольной версии — ZIP-архив с `manifest.json` и `plugin.py`. Его можно установить через **Плагины** кнопкой **«Импорт из архива»**.
Плагин может добавить свою страницу или подписаться на [события плеера](docs/ui-map.md).

Этот пример выводит исполнителя и название при смене трека.

```python
from quantis.models.track import Track
from quantis.plugins.base import BasePlugin


class HelloPlugin(BasePlugin):
    name = "Hello Plugin"

    async def on_load(self) -> None:
        self.subscribe("track_changed", self._on_track_changed)

    def _on_track_changed(self, track: Track) -> None:
        print(f"▶ {track.author} — {track.title}")
```

</details>

<details>
<summary><strong>Планы развития</strong></summary>

- Воспроизведение музыки из локальных папок, включая FLAC.
- Поддержка Spotify и VK.
- Новые плагины для визуализации музыки и голосовых объявлений между треками.

</details>

<p align="center">
  <a href="https://pay.cloudtips.ru/p/c8c0b13b"><img src="docs/assets/readme/support.svg" alt="Поддержать Quantis на CloudTips" width="100%"></a>
</p>

<p align="center">
  <sub>© <a href="https://github.com/Really-Fun">Really-Fun</a> · <a href="LICENSE">GNU GPL v3</a></sub>
</p>
