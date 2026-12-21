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
import subprocess
import sys
import tempfile
import urllib.request

RELEASES_API = "https://api.github.com/repos/dvp1217/Document-anonymization/releases/latest"
RELEASES_PAGE = "https://github.com/dvp1217/Document-anonymization/releases/latest"
USER_AGENT = "DocumentAnonymizer-Updater"


def _platform():
    """Платформа без жёсткой зависимости от kivy (для тестов и устойчивости)."""
    try:
        from kivy.utils import platform
        return platform
    except Exception:
        p = sys.platform.lower()
        if p.startswith("win"):
            return "win"
        if p == "darwin":
            return "macosx"
        if "android" in p:
            return "android"
        return "linux"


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


def _verify_contexts():
    """SSL-контексты для проверки TLS: бандл certifi → системный CA.

    На Android у python-for-android обычно нет системных CA — помогает certifi,
    если сеть не перехватывает https. На Windows/Linux с перехватывающим
    прокси работает системный магазин. Отключение проверки недопустимо —
    обновление скачивает исполняемый файл.
    """
    ctxs = []
    try:
        import ssl
        try:
            import certifi
            ctxs.append(ssl.create_default_context(cafile=certifi.where()))
        except Exception:
            pass
        try:
            ctxs.append(ssl.create_default_context())
        except Exception:
            pass
    except Exception:
        pass
    return ctxs


def _urlopen(req, timeout):
    """urlopen с проверкой TLS: certifi → системный магазин.

    Любые ошибки сертификата после обеих попыток превращаются в понятное
    сообщение о перехвате https в сети, остальные ошибки (HTTP-коды и т.п.)
    отдаём как есть.
    """
    import ssl
    import urllib.error
    last = None
    for ctx in _verify_contexts():
        try:
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        except urllib.error.URLError as e:
            reason = str(getattr(e, "reason", e))
            if any(s in reason for s in ("CERTIFICATE_VERIFY_FAILED",
                                         "certificate verify failed",
                                         "unable to get local issuer")):
                last = e
                continue
            raise
        except ssl.SSLError as e:
            last = e
            continue
    if last is not None:
        raise RuntimeError(
            "не удалось проверить TLS-сертификат — возможно, сеть перехватывает https. "
            f"Подробности: {last}")
    return urllib.request.urlopen(req, timeout=timeout)


def _http_get(url, timeout=10):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    })
    with _urlopen(req, timeout) as r:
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

    platform = _platform()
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
    with _urlopen(req, timeout) as r:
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
    platform = _platform()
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


def as_py_str(value):
    """Надёжно привести значение pyjnius к чистой Python str.

    pyjnius может возвращать java.lang.String прокси вместо str — тогда
    Python-строковые операции (startswith и т.п.) падают. Нам везде нужен
    именно `str`. Возвращает None, если значение превратить не удалось.
    """
    if value is None:
        return None
    if type(value) is str:
        return value
    try:
        s = str(value)
    except Exception:
        return None
    if s is None:
        return None
    s = s.strip()
    if not s or s.startswith("<jnius") or s.startswith("<__main__"):
        return None
    return s


def _mediastore_target():
    """URI таблицы для записи в Downloads (MediaStore).

    На API 29+ — MediaStore.Downloads, иначе — MediaStore.Files.
    Возвращает (uri_object, use_relative_path: bool).
    """
    from jnius import autoclass
    try:
        BuildVersion = autoclass("android.os.Build$VERSION")
        sdk = int(BuildVersion.SDK_INT)
    except Exception:
        sdk = 29  # по умолчанию считаем современный Android
    if sdk >= 29:
        try:
            Downloads = autoclass("android.provider.MediaStore$Downloads")
            return Downloads.EXTERNAL_CONTENT_URI, True
        except Exception:
            pass  # старый/урезанный Android: падаем в Files-таблицу
    Files = autoclass("android.provider.MediaStore$Files")
    return Files.getContentUri("external"), False


def _save_apk_to_downloads(apk_path, display_name):
    """Копирует APK в Downloads через MediaStore.

    Возвращает content:// URI (Python str). При ошибке — RuntimeError
    с причиной (раньше ошибка терялась и APK «не ставился молча»).
    """
    try:
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        context = PythonActivity.mActivity
        ContentValues = autoclass("android.content.ContentValues")
        resolver = context.getContentResolver()

        values = ContentValues()
        # Колонка MediaStore — "_display_name" (MediaStore.MediaColumns.DISPLAY_NAME),
        # не "display_name": иначе insert падает с IllegalArgumentException
        values.put("_display_name", display_name)
        values.put("mime_type", "application/vnd.android.package-archive")
        target, use_relative_path = _mediastore_target()
        if use_relative_path:
            values.put("relative_path", "Download/")
        uri = resolver.insert(target, values)
        if uri is None:
            raise RuntimeError("MediaStore вернул пустой URI (вставка отклонена)")
        out = resolver.openOutputStream(uri)
        if out is None:
            raise RuntimeError("MediaStore не открыл поток для записи")
        try:
            with open(apk_path, "rb") as f:
                while True:
                    chunk = f.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)   # Python bytes -> Java byte[]
        finally:
            try:
                out.close()
            except Exception:
                pass
        s = as_py_str(uri.toString() if hasattr(uri, "toString") else uri)
        if not s:
            s = as_py_str(uri)
        if not s or not s.startswith("content://"):
            raise RuntimeError("MediaStore вернул URI в неожиданном формате")
        return s
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"{type(e).__name__}: {e}")


def apply_update_android(apk_path, display_name="DocumentAnonymizer-update.apk"):
    """Android: открыть системный установщик с APK из Downloads.

    Требует одноразового доступа «Установка из неизвестных источников»
    для приложения; при любой неудаче открывает страницу релиза в браузере.
    Возвращает (ok, message) с реальной причиной ошибки.
    """
    try:
        uri_str = _save_apk_to_downloads(apk_path, display_name)
    except Exception as e:
        open_url(RELEASES_PAGE)
        return False, f"Не удалось сохранить APK ({e}). Открыл страницу загрузки в браузере."
    try:
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        context = PythonActivity.mActivity
        Intent = autoclass("android.content.Intent")
        Uri = autoclass("android.net.Uri")
        uri = Uri.parse(uri_str)  # чистая Python str — перегрузки pyjnius не путаются
        intent = Intent(Intent.ACTION_INSTALL_PACKAGE)
        intent.setDataAndType(uri, "application/vnd.android.package-archive")
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(intent)
        return True, "APK сохранён в Downloads. Откройте установщик для установки."
    except Exception as e:
        open_url(RELEASES_PAGE)
        return False, f"Не удалось открыть установщик ({e}). Открыл страницу загрузки в браузере."
