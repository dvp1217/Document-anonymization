# -*- coding: utf-8 -*-
"""PyInstaller hook for Kivy (свой, автособирающий).

Встроенный PyInstaller-хук Kivy вызывает collect_submodules('kivy.core') —
миллионы строк лога и сборка дольше 40 минут. Его мы не используем.

Что делает этот хук:

1. Кладёт data/ и modules/ Kivy в layout `kivy_install/data`,
   `kivy_install/modules` — его ожидает стандартный runtime hook
   (pyi_rth_kivy), который сам подхватывается по имени хука `hook-kivy.py`.
2. Регистрирует DLL-директории kivy_deps (sdl2/glew/angle) в sys.path, чтобы
   binary dependency analysis нашёл и положил SDL2.dll и т.д. Дополнительно
   все DLL из dep_bins пакетов kivy_deps включены в binaries явно (в корень
   бандла) — чтобы DLL, загружаемые динамически, тоже были в сборке.
3. hiddenimports собираются АВТОМАТИЧЕСКИМ обходом пакета kivy на диске:
   все *.py-модули (в т.ч. лениво создаваемые через Factory, например
   kivy.uix.treeview для FileChooserListView) и все расширения
   (*.so / *.pyd, включая Cython-модули kivy.graphics.buffer, vbo, shader и т.д.).
   Раньше статический список был неполным — v1.0.0 падал с
   ModuleNotFoundError('kivy.graphics.buffer'), v1.0.1 — с
   ModuleNotFoundError('kivy.uix.treeview'). Обход снимает проблему целиком;
   модули, которые не существуют в колесе данной платформы, просто не попадут
   в список. Импорт самих модулей выполняется под KIVY_DOC=1
   (безопасно для изолированного бинарного анализа).
"""
import glob
import os
import re
import sys

import kivy

_KIVY_ROOT = os.path.dirname(kivy.__file__)
_KIVY_BASE = os.path.dirname(_KIVY_ROOT)  # .../site-packages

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


def _collect_kivy_modules():
    mods = []
    for dirpath, dirs, files in os.walk(_KIVY_ROOT):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        rel = os.path.relpath(dirpath, _KIVY_BASE)
        prefix = rel.replace(os.sep, '.')
        for f in files:
            if f.endswith('.py'):
                name = f[:-3]
                if name == '__init__':
                    mods.append(prefix)
                else:
                    mods.append(prefix + '.' + name)
                continue
            m = re.match(r'^([A-Za-z_]\w*)\.(cpython-|cp)\d', f)
            if m and (f.endswith('.so') or f.endswith('.pyd')):
                mods.append(prefix + '.' + m.group(1))
    return mods


hiddenimports = sorted(set(_collect_kivy_modules()))
