# -*- coding: utf-8 -*-
"""PyInstaller hook for Kivy, replacing the upstream one.

The upstream Kivy hook calls collect_submodules('kivy.core'), which imports
every Kivy provider in an isolated subprocess and produces an enormous log
(millions of lines, 40+ minutes) — hanging the CI build.

Kivy providers are lazy-loaded at runtime via Factory, so the frozen app
only needs the providers below for Windows (SDL2 window/text/image, PIL image,
winctypes clipboard). Data files (.kv, images) are collected from the package
directly — pure filesystem walk, no imports.
"""
from PyInstaller.utils.hooks import collect_data_files

datas = collect_data_files("kivy", include_py_files=False)

hiddenimports = [
    "kivy.factory",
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
    "kivy.uix.boxlayout",
    "kivy.uix.button",
    "kivy.uix.label",
    "kivy.uix.textinput",
    "kivy.uix.filechooser",
    "kivy.uix.popup",
    "kivy.uix.gridlayout",
    "kivy.uix.scrollview",
    "kivy.uix.progressbar",
    "kivy.uix.checkbox",
    "kivy.uix.widget",
]

excludes = []
