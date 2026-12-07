# -*- coding: utf-8 -*-
"""Автообновление Document Anonymizer из GitHub Releases.

Поток: проверка последней версии → при наличии новой — скачивание ассета
(.exe для Windows / .apk для Android) → установка:

  * Windows: PowerShell-скрипт ждёт выхода текущего процесса, подменяет
    DocumentAnonymizer.exe и запускает его заново. Пользователь ничего
    не делает (работает только в собранном exe — sys.frozen).
  * Android: APK копируется в Downloads через MediaStore и открывается
    системным установщиком пакетов (нужен одноразовый доступ
    «Установка из неизвестных источников»; иначе — открывается страница
    релиза в браузере).

Работает только при наличии сети; без сети проверка тихо пропускается.
Все сетевые операции выполняются в фоновых потоках, UI обновляется через Clock.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

RELEASES_API = "https://api.github.com/repos/dvp1217/Document-anonymization/releases/latest"
RELEASES_PAGE = "https://github.com/dvp1217/Document-anonymization/releases/latest"
USER_AGENT = "DocumentAnonymizer-Updater"


def parse_version(s):
    """'v1.2.3' -> (1, 2, 3); нестандартные суффиксы отбрасываются."""
    s = (s or "").strip().lstrip("vV")
    nums = []
    for part in re.split(r"[.\-+_]", s):
        m = re.match(r"\d+", part)
        nums.append(int(m.group()) if m else 0)
    return tuple(nums) if nums else (0,)


def is_newer(remote, current):
    return parse_version(remote) > parse_version(current)


def _http_get(url, timeout=10):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def check_for_update(current_version, timeout=10, strict=False):
    """Спрашивает GitHub о последнем релизе.

    Возвращает dict {tag, name, url, asset_name, notes} если доступна новая
    версия, иначе None. По умолчанию любые ошибки (нет сети и т.п.) дают None;
    в strict-режиме ошибки сети/HTTP пробрасываются — для ручной проверки,
    чтобы показать честное «не удалось проверить» вместо «актуальная версия».
    """
    try:
        data = json.loads(_http_get(RELEASES_API, timeout=timeout).decode("utf-8"))
    except Exception:
        if strict:
            raise
        return None
    tag = str(data.get("tag_name") or "")
    if not tag or not is_newer(tag, current_version):
        return None

    from kivy.utils import platform
    want_ext = ".apk" if platform == "android" else (".exe" if platform == "win" else None)
    assets = data.get("assets") or []
    asset = None
    if want_ext:
        for a in assets:
            if str(a.get("name", "")).lower().endswith(want_ext):
                asset = a
                break
    if asset is None and assets:
        asset = assets[0]
    return {
        "tag": tag,
        "name": str(data.get("name") or tag),
        "url": (asset or {}).get("browser_download_url") or RELEASES_PAGE,
        "asset_name": str((asset or {}).get("name") or ""),
        "notes": str(data.get("body") or "")[:1500],
    }


def download_file(url, dest, progress=None, timeout=120, chunk_size=65536):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        try:
            total = int(r.headers.get("Content-Length") or 0)
        except Exception:
            total = 0
        done = 0
        with open(dest, "wb") as f:
            while True:
                chunk = r.read(chunk_size)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress is not None and total:
                    try:
                        progress(done / total)
                    except Exception:
                        pass
    return dest


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def apply_update_windows(new_exe):
    """Windows: подменить запущенный exe после его выхода и перезапустить.

    Возвращает (ok, message). Только для собранного exe (sys.frozen).
    """
    target = sys.executable
    if not is_frozen():
        return False, "Автозамена работает только в собранном .exe"
    script = os.path.join(tempfile.gettempdir(), "documentanonymizer_update.ps1")

    def q(s):
        return str(s).replace("'", "''")

    ps = (
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        f"$pidToWait = {os.getpid()}\n"
        "while (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue) "
        "{ Start-Sleep -Milliseconds 300 }\n"
        f"Copy-Item -LiteralPath '{q(new_exe)}' -Destination '{q(target)}' -Force\n"
        f"Start-Process -LiteralPath '{q(target)}'\n"
        f"Remove-Item -LiteralPath '{q(new_exe)}' -Force\n"
        "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force\n"
    )
    try:
        with open(script, "w", encoding="utf-8") as f:
            f.write(ps)
        CREATE_NO_WINDOW = 0x08000000
        subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File", script],
            creationflags=CREATE_NO_WINDOW,
            close_fds=True,
        )
        return True, "Обновление установлено. Приложение будет перезапущено."
    except Exception as e:
        return False, f"Не удалось запустить обновление: {e}"


def open_url(url):
    """Открыть URL системным способом (браузер / просмотрщик)."""
    from kivy.utils import platform
    if platform == "android":
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        context = PythonActivity.mActivity
        Intent = autoclass("android.content.Intent")
        Uri = autoclass("android.net.Uri")
        intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(intent)
        return True
    try:
        if platform == "win":
            os.startfile(url)  # noqa
        else:
            subprocess.Popen(["xdg-open", url], close_fds=True)
        return True
    except Exception:
        try:
            import webbrowser
            webbrowser.open(url)
            return True
        except Exception:
            return False


def _save_apk_to_downloads(apk_path, display_name):
    """Копирует APK в Downloads через MediaStore. Возвращает content:// URI или None."""
    try:
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        context = PythonActivity.mActivity
        ContentValues = autoclass("android.content.ContentValues")
        MediaStore = autoclass("android.provider.MediaStore")
        resolver = context.getContentResolver()

        values = ContentValues()
        values.put("display_name", display_name)
        values.put("mime_type", "application/vnd.android.package-archive")
        values.put("relative_path", "Download/")
        uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
        if uri is None:
            return None
        out = resolver.openOutputStream(uri)
        if out is None:
            return None
        try:
            with open(apk_path, "rb") as f:
                shutil.copyfileobj(f, out)
        finally:
            out.close()
        return uri
    except Exception:
        return None


def apply_update_android(apk_path, display_name="DocumentAnonymizer-update.apk"):
    """Android: открыть системный установщик с APK из Downloads.

    Требует одноразового доступа «Установка из неизвестных источников»
    для приложения; при любой неудаче открывает страницу релиза в браузере.
    Возвращает (ok, message).
    """
    uri = _save_apk_to_downloads(apk_path, display_name)
    if uri is not None:
        try:
            from jnius import autoclass
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            context = PythonActivity.mActivity
            Intent = autoclass("android.content.Intent")
            intent = Intent(Intent.ACTION_INSTALL_PACKAGE)
            intent.setDataAndType(uri, "application/vnd.android.package-archive")
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            context.startActivity(intent)
            return True, "APK сохранён в Downloads. Откройте установщик для установки."
        except Exception as e:
            open_url(RELEASES_PAGE)
            return False, f"Не удалось открыть установщик ({e}). Открыл страницу загрузки в браузере."
    open_url(RELEASES_PAGE)
    return False, "Не удалось сохранить APK. Открыл страницу загрузки в браузере."
