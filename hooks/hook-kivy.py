# -*- coding: utf-8 -*-
"""PyInstaller hook for Kivy (свой статический вариант).

Встроенный PyInstaller-хук Kivy вызывает collect_submodules('kivy.core') —
миллионы строк лога и сборка дольше 40 минут. Этот хук:

1. Кладёт data/ и modules/ Kivy в layout `kivy_install/data`,
   `kivy_install/modules` — его ожидает стандартный runtime hook
   (pyi_rth_kivy), который сам подхватывается по имени хука `hook-kivy.py`.
2. Регистрирует DLL-директории kivy_deps (sdl2/glew/angle) в sys.path, чтобы
   binary dependency analysis нашёл и положил SDL2.dll, glew32.dll и т.д.
3. Перечисляет hiddenimports явно — без collect_submodules.

Провайдеры Kivy лениво загружаются через Factory в рантайме.
"""
import os
import sys

import kivy

datas = [
    (kivy.kivy_data_dir,
     os.path.join('kivy_install', os.path.basename(kivy.kivy_data_dir))),
    (kivy.kivy_modules_dir,
     os.path.join('kivy_install', os.path.basename(kivy.kivy_modules_dir))),
]

try:
    import kivy_deps
    import pkgutil
    import importlib
    for importer, modname, ispkg in pkgutil.iter_modules(kivy_deps.__path__):
        if not ispkg:
            continue
        try:
            mod = importlib.import_module('kivy_deps.' + modname)
        except Exception:
            continue
        dep_bins = getattr(mod, 'dep_bins', None)
        if dep_bins:
            sys.path.extend(dep_bins)
except Exception:
    # kivy_deps не установлены (не Windows) — DLL собирать нечего.
    pass

hiddenimports = [
    "kivy.factory",
    "kivy.weakmethod",
    "kivy.core.gl",
    "kivy.graphics",
    "kivy.graphics.cgl",
    "kivy.graphics.cgl_backend_gl",
    "kivy.core.window._window_sdl2",
    "kivy.core.window.window_sdl2",
    "kivy.core.window.window_info",
    "kivy.core.text._text_sdl2",
    "kivy.core.text.text_sdl2",
    "kivy.core.text.text_layout",
    "kivy.core.text.markup",
    "kivy.core.image._img_sdl2",
    "kivy.core.image.img_sdl2",
    "kivy.core.image.img_pil",
    "kivy.core.image.img_tex",
    "kivy.core.image.img_dds",
    "kivy.core.clipboard._clipboard_sdl2",
    "kivy.core.clipboard.clipboard_sdl2",
    "kivy.core.clipboard.clipboard_winctypes",
    "kivy.core.clipboard.clipboard_dummy",
    "kivy.core.audio.audio_sdl2",
    "kivy.uix.boxlayout",
    "kivy.uix.button",
    "kivy.uix.checkbox",
    "kivy.uix.label",
    "kivy.uix.textinput",
    "kivy.uix.filechooser",
    "kivy.uix.popup",
    "kivy.uix.gridlayout",
    "kivy.uix.scrollview",
    "kivy.uix.progressbar",
    "kivy.uix.widget",
    "kivy.uix.behaviors",
    "kivy.uix.floatlayout",
    "kivy.lang",
    "kivy.input",
    "kivy.input.postproc",
    "kivy.input.providers",
]
