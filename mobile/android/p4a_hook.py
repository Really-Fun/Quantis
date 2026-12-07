"""Хуки python-for-android (buildozer p4a.hook).

Выполняются в папке dist перед build.py, который собирает из шаблонов
ресурсы и манифест.
"""

from pathlib import Path

# Фон приложения (Theme.bg).
BG = "#0B0D12"

# Стиль активности KivySupportCutout — без родителя и без фона: пока стартует
# Python, Android показывал белое окно между заставкой и интерфейсом. Тёмный
# фон окна и заставки (API 31+), панели — в тон.
_THEME_ITEMS = """
        <item name="android:windowBackground">@color/quantis_bg</item>
        <item name="android:colorBackground">@color/quantis_bg</item>
        <item name="android:statusBarColor">@color/quantis_bg</item>
        <item name="android:navigationBarColor">@color/quantis_bg</item>
        <item name="android:windowSplashScreenBackground">@color/quantis_bg</item>"""
_MARK = "quantis_bg"


def _dark_theme() -> None:
    strings = Path("templates/strings.tmpl.xml")
    text = strings.read_text(encoding="utf-8")
    if _MARK in text:
        return
    anchor = '<item name="android:windowNoTitle">true</item>'
    if anchor not in text:
        print("[quantis] p4a_hook: стиль активности не найден, фон не задан")
        return
    text = text.replace(anchor, anchor + _THEME_ITEMS, 1)
    text = text.replace(
        "</resources>", f'    <color name="quantis_bg">{BG}</color>\n</resources>', 1
    )
    strings.write_text(text, encoding="utf-8")
    print("[quantis] p4a_hook: тёмный фон окна и заставки")


# Android PackageManager (NativeLibraryHelper) при extractNativeLibs="true"
# на Android <= 13 и OEM-прошивках (ColorOS/Realme, MIUI и др.) извлекает из
# lib/<abi>/ только файлы вида lib*.so. Шаблон p4a qt и рецепт PySide6 кладут
# туда Python-расширения Qt*.abi3.so без префикса lib и прописывают их в
# load_local_libs — QtLoader падает на старте с UnsatisfiedLinkError
# ("library '.../QtCore.abi3.so' not found") и вызывает System.exit(-1).
# Сами модули Qt*.abi3.so уже лежат в libpybundle.so (site-packages/PySide6/)
# и загружаются Python напрямую; в load_local_libs нужны только lib*.so
# (libshiboken6.abi3.so, libpyside6.abi3.so, libpyside6qml.abi3.so и плагины).
_ABI3_ITEM = "        <item>{{ arch }};Qt{{ qt_lib }}.abi3.so</item>\n"


def _strip_non_lib_abi3() -> None:
    libs_tmpl = Path("templates/libs.tmpl.xml")
    if libs_tmpl.exists():
        text = libs_tmpl.read_text(encoding="utf-8")
        if _ABI3_ITEM in text:
            libs_tmpl.write_text(text.replace(_ABI3_ITEM, "", 1), encoding="utf-8")
            print("[quantis] p4a_hook: убрал Qt*.abi3.so из load_local_libs (Android <= 13)")

    removed = 0
    for path in Path("libs").glob("*/Qt*.abi3.so"):
        path.unlink(missing_ok=True)
        removed += 1
    if removed:
        print(f"[quantis] p4a_hook: убрал {removed} дублей Qt*.abi3.so из libs/")


def before_apk_build(toolchain) -> None:
    # В шаблоне бутстрапа qt нет res/mipmap-anydpi-v26, а build.py пишет туда
    # icon.xml адаптивного значка, не создавая папку (FileNotFoundError).
    Path("src/main/res/mipmap-anydpi-v26").mkdir(parents=True, exist_ok=True)
    _dark_theme()
    _strip_non_lib_abi3()
