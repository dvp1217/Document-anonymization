# -*- coding: utf-8 -*-
"""PyInstaller hook for Kivy (свой статический вариант).

Встроенный PyInstaller-хук Kivy вызывает collect_submodules('kivy.core') —
миллионы строк лога и сборка дольше 40 минут. Этот хук:

1. Кладёт data/ и modules/ Kivy в layout `kivy_install/data`,
   `kivy_install/modules` — его ожидает стандартный runtime hook
   (pyi_rth_kivy), который сам подхватывается по имени хука `hook-kivy.py`.
2. Регистрирует DLL-директории kivy_deps (sdl2/glew/angle) в sys.path, чтобы
   binary dependency analysis нашёл и положил SDL2.dll и т.д. Дополнительно
   все DLL из dep_bins пакетов kivy_deps включены в binaries явно (в корень
   бандла) — чтобы DLL, загружаемые динамически, тоже были в сборке.
3. Перечисляет ВСЕ расширения Cython (kivy/**/*.so) явно — modulegraph не
   анализирует .pyx и не видит C-уровневых переходов между ними. Урок из
   v1.0.0: без kivy.graphics.buffer и company EXE падал с
   ModuleNotFoundError при старте.
"""
import glob
import os
import sys

import kivy

_KIVY_ROOT = os.path.dirname(kivy.__file__)

datas = [
    (kivy.kivy_data_dir,
     os.path.join('kivy_install', os.path.basename(kivy.kivy_data_dir))),
    (kivy.kivy_modules_dir,
     os.path.join('kivy_install', os.path.basename(kivy.kivy_modules_dir))),
]

binaries = []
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
        if not dep_bins:
            continue
        sys.path.extend(dep_bins)
        for dep_bin in dep_bins:
            for pattern in ('*.dll', '*.DLL'):
                for f in glob.glob(os.path.join(dep_bin, pattern)):
                    binaries.append((f, '.'))
except Exception:
    # kivy_deps не установлены (не Windows) — DLL собирать нечего.
    pass

hiddenimports = [
    # --- клавиатурный ввод / события (cython, не видны из .py) ---
    "kivy._clock",
    "kivy._event",
    "kivy._metrics",
    "kivy.properties",
    "kivy.weakproxy",
    # --- ядро (провайдеры) ---
    "kivy.weakmethod",
    "kivy.core.gl",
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
    # --- graphics: всё, что есть в kivy/graphics (.pyx) ---
    "kivy.graphics",
    "kivy.graphics.boxshadow",
    "kivy.graphics.buffer",
    "kivy.graphics.compiler",
    "kivy.graphics.context",
    "kivy.graphics.context_instructions",
    "kivy.graphics.cgl",
    "kivy.graphics.cgl_backend",
    "kivy.graphics.cgl_backend.cgl_debug",
    "kivy.graphics.cgl_backend.cgl_gl",
    "kivy.graphics.cgl_backend.cgl_glew",
    "kivy.graphics.cgl_backend.cgl_mock",
    "kivy.graphics.cgl_backend.cgl_sdl2",
    "kivy.graphics.fbo",
    "kivy.graphics.gl_instructions",
    "kivy.graphics.instructions",
    "kivy.graphics.opengl",
    "kivy.graphics.opengl_utils",
    "kivy.graphics.scissor_instructions",
    "kivy.graphics.shader",
    "kivy.graphics.stencil_instructions",
    "kivy.graphics.svg",
    "kivy.graphics.tesselator",
    "kivy.graphics.texture",
    "kivy.graphics.transformation",
    "kivy.graphics.vbo",
    "kivy.graphics.vertex",
    "kivy.graphics.vertex_instructions",
    # --- UI ---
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
    "kivy.uix.floatlayout",
    "kivy.uix.relativelayout",
    "kivy.uix.anchorlayout",
    "kivy.uix.behaviors",
    "kivy.uix.modalview",
    "kivy.uix.stacklayout",
    "kivy.uix.splitter",
    "kivy.lang",
    "kivy.input",
    "kivy.input.postproc",
    "kivy.input.providers",
    "kivy.modules",
    "kivy.cache",
]
