# -*- coding: utf-8 -*-
"""Document Anonymizer v1.1.1 — обезличивание PDF локально.

Функции:
  1. Открыть PDF, закрасить белым (пустые места) подписи, ФИО, организации
     и реквизиты, города, улицы, денежные суммы.
  2. Сохранить на устройство + поделиться (Android Intent / Windows Explorer).
  3. Работает локально, локальный ИИ (без интернета).

Запуск: python main.py
"""
import os
import sys
import shutil
import tempfile
import threading
import time

# --- Kivy ---
from kivy.app import App
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.checkbox import CheckBox
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from kivy.uix.progressbar import ProgressBar
from kivy.uix.filechooser import FileChooserListView
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.clock import Clock
from kivy.metrics import dp
from kivy.utils import platform

from anonymizer.pdf_processor import PDFProcessor
from anonymizer.ai_engine import LocalAIEngine
import updater

APP_NAME = "Document Anonymizer"
APP_VERSION = "1.1.1"

TYPE_LABELS = {
    "fio": "ФИО (имена, фамилии)",
    "org": "Организации и их названия",
    "requisites": "Реквизиты (ИНН, ОГРН, счета, паспорта)",
    "city": "Города",
    "street": "Улицы и адреса",
    "signature": "Подписи",
    "money": "Денежные суммы",
    "graphics": "Подписи и логотипы (изображения/векторная графика)",
}


def default_output_path(input_path):
    base, ext = os.path.splitext(input_path)
    return base + "_anonymized" + (ext or ".pdf")


def base_save_dir():
    """Базовая папка по умолчанию для выбора файлов."""
    if platform == "android":
        try:
            from plyer import storagepath
            d = storagepath.get_external_storage_dir() or storagepath.get_documents_dir()
            if d and os.path.isdir(d):
                return d
        except Exception:
            pass
        try:
            return App.get_running_app().user_data_dir
        except Exception:
            return os.path.expanduser("~")
    home = os.path.expanduser("~")
    for cand in (os.path.join(home, "Downloads"), os.path.join(home, "Документы"), home):
        if os.path.isdir(cand):
            return cand
    return home


def save_copy_android(src_path, filename):
    """Сохранить копию в Downloads через MediaStore (API 29+; на старых — Files).

    Возвращает content:// URI (Python str). При любой ошибке — RuntimeError
    с реальной причиной (раньше исключения молча проглатывались, и сохранение
    «не происходило» без единого объяснения).
    """
    try:
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        context = PythonActivity.mActivity
        ContentValues = autoclass("android.content.ContentValues")
        resolver = context.getContentResolver()

        try:
            BuildVersion = autoclass("android.os.Build$VERSION")
            sdk = int(BuildVersion.SDK_INT)
        except Exception:
            sdk = 29  # по умолчанию — современный Android
        if sdk >= 29:
            try:
                Downloads = autoclass("android.provider.MediaStore$Downloads")
                target = Downloads.EXTERNAL_CONTENT_URI
            except Exception:
                Files = autoclass("android.provider.MediaStore$Files")
                target = Files.getContentUri("external")
        else:
            Files = autoclass("android.provider.MediaStore$Files")
            target = Files.getContentUri("external")

        values = ContentValues()
        # Колонка MediaStore — "_display_name" (MediaStore.MediaColumns.DISPLAY_NAME),
        # не "display_name": иначе insert падает с IllegalArgumentException
        values.put("_display_name", filename)
        values.put("mime_type", "application/pdf")
        if sdk >= 29:
            values.put("relative_path", "Download/")
        uri = resolver.insert(target, values)
        if uri is None:
            raise RuntimeError("MediaStore вернул пустой URI (вставка отклонена)")
        out = resolver.openOutputStream(uri)
        if out is None:
            raise RuntimeError("MediaStore не открыл поток для записи")
        try:
            with open(src_path, "rb") as f:
                while True:
                    chunk = f.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)  # Python bytes -> Java byte[]
        finally:
            try:
                out.close()
            except Exception:
                pass
        s = updater.as_py_str(uri.toString() if hasattr(uri, "toString") else uri)
        if not s:
            s = updater.as_py_str(uri)
        if not s or not s.startswith("content://"):
            raise RuntimeError("MediaStore вернул URI в неожиданном формате")
        return s
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"{type(e).__name__}: {e}")


def share_file_android(content_uri, filename):
    """Открыть системный диалог «Поделиться» с PDF.

    content_uri может быть content:// URI (Python str / pyjnius-строка) или
    путём к файлу — pyjnius-объекты сюда прокидывать нельзя: они ломают
    перегрузку Uri.parse. Ошибки — RuntimeError с причиной.
    """
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    context = PythonActivity.mActivity
    Intent = autoclass("android.content.Intent")
    Uri = autoclass("android.net.Uri")

    intent = Intent(Intent.ACTION_SEND)
    intent.setType("application/pdf")

    s = updater.as_py_str(content_uri)
    shared = False
    if s and s.startswith("content://"):
        uri = Uri.parse(s)  # чистая Python str — pyjnius видит верный тип
        intent.putExtra(Intent.EXTRA_STREAM, uri)
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        shared = True
    else:
        # fallback: файловая URI через Uri.fromFile (строковый file:// со
        # пробелами/кириллицей — битая URI, плюс FileUriExposed на API 24+)
        path = s or (content_uri if isinstance(content_uri, str) else None)
        if path and os.path.exists(os.path.abspath(path)):
            file_path = os.path.abspath(path)
            File = autoclass("java.io.File")
            uri = Uri.fromFile(File(file_path))
            intent.putExtra(Intent.EXTRA_STREAM, uri)
            shared = True
    if not shared:
        raise RuntimeError(
            "нет корректного content:// URI — сначала сохраните документ на устройство")
    intent.putExtra(Intent.EXTRA_SUBJECT, "Обезличенный PDF")
    chooser = Intent.createChooser(intent, "Поделиться документом")
    chooser.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    context.startActivity(chooser)


def _android_resolver_and_activity():
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    activity = PythonActivity.mActivity
    return activity, activity.getContentResolver()


def _android_display_name(uri):
    """Имя файла для content:// URI (или None)."""
    try:
        activity, resolver = _android_resolver_and_activity()
        cursor = resolver.query(uri, None, None, None, None)
        if cursor is None:
            return None
        try:
            if cursor.moveToFirst():
                idx = cursor.getColumnIndex("_display_name")
                if idx != -1:
                    name = cursor.getString(idx)
                    if name:
                        return os.path.basename(str(name))
        finally:
            try:
                cursor.close()
            except Exception:
                pass
    except Exception:
        pass
    return None


def copy_content_uri_to_cache(uri_string, display_name=None):
    """Скопировать content:// документ во временный файл приложения.

    Возвращает путь к локальному файлу или None. pypdf/pypdfium2 не умеют
    читать content:// URI напрямую, поэтому копия обязательна. Пикер
    (ACTION_OPEN_DOCUMENT) выдаёт приложению read-доступ к выбранному
    документу, разрешения на storage не нужны.
    """
    from jnius import autoclass
    Uri = autoclass("android.net.Uri")
    activity, resolver = _android_resolver_and_activity()
    uri = Uri.parse(uri_string) if isinstance(uri_string, str) else uri

    name = display_name or _android_display_name(uri) or "document.pdf"
    name = os.path.basename(name) or "document.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"

    try:
        cache_dir = App.get_running_app().user_data_dir
    except Exception:
        cache_dir = os.path.join(os.path.expanduser("~"), "cache")
    os.makedirs(cache_dir, exist_ok=True)
    dest = os.path.join(cache_dir, "picked_" + name.replace("/", "_"))

    # Конвертация byte[] в pyjnius не даёт "читать в свой буфер", поэтому
    # забираем у ContentResolver нативный файловый дескриптор и копируем
    # его средствами Python (pipe или обычный файл — os.read справляется).
    pfd = None
    fd = -1
    try:
        pfd = resolver.openFileDescriptor(uri, "r")
        if pfd is None:
            return None
        fd = pfd.detachFd()
    except Exception:
        try:
            if pfd is not None:
                pfd.close()
        except Exception:
            pass
        return None

    try:
        with os.fdopen(fd, "rb") as src, open(dest, "wb") as dst:
            shutil.copyfileobj(src, dst, 256 * 1024)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        return None
    if not os.path.exists(dest) or os.path.getsize(dest) == 0:
        return None
    return dest


class _AndroidPdfPicker:
    """Системный пикер PDF через ACTION_OPEN_DOCUMENT.

    Результат приходит асинхронно в on_activity_result (python-for-android
    диспетчеризует его в Python), поэтому выбранный путь передаётся через
    callback on_path(path_or_None, display_name_or_None).
    """

    REQUEST_CODE = 0x0DC3  # arbitrary unique request code

    def __init__(self, on_path):
        from android import activity  # только на устройстве (p4a)
        self.on_path = on_path
        activity.bind(on_activity_result=self._on_activity_result)
        self._activity_helper = activity

    def open(self):
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        ctx = PythonActivity.mActivity
        Intent = autoclass("android.content.Intent")
        intent = Intent(Intent.ACTION_OPEN_DOCUMENT)
        intent.setType("application/pdf")
        intent.addCategory(Intent.CATEGORY_OPENABLE)
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        ctx.startActivityForResult(intent, self.REQUEST_CODE)

    def _on_activity_result(self, request_code, result_code, data):
        if request_code != self.REQUEST_CODE:
            return
        Activity = None
        try:
            from jnius import autoclass
            Activity = autoclass("android.app.Activity")
        except Exception:
            pass
        ok = result_code == (Activity.RESULT_OK if Activity else -1)
        if not ok or data is None:
            Clock.schedule_once(lambda dt: self.on_path(None, None))
            return
        uri = None
        try:
            uri = data.getData()
        except Exception:
            uri = None
        if uri is None:
            Clock.schedule_once(lambda dt: self.on_path(None, None))
            return
        display_name = _android_display_name(uri)
        try:
            uri_string = uri.toString()
        except Exception:
            uri_string = str(uri)
        try:
            path = copy_content_uri_to_cache(uri_string, display_name)
        except Exception:
            path = None
        Clock.schedule_once(lambda dt: self.on_path(path, display_name))


def _wrap_label(text, font_size="14sp", bold=False, halign="left",
                min_height=None, color=None):
    """Label, которая переносит текст и сама подбирает высоту."""
    if min_height is None:
        min_height = dp(28)
    kwargs = dict(text=text, font_size=font_size, bold=bold, halign=halign,
                  valign="middle", size_hint_y=None)
    if color:
        kwargs["color"] = color
    lbl = Label(**kwargs)

    def _resize(inst, *_):
        inst.text_size = (inst.width, None)
        h = max(inst.texture_size[1] + dp(6), min_height)
        inst.height = h

    lbl.bind(width=_resize)
    lbl.bind(texture_size=lambda inst, ts: setattr(
        inst, "height", max(ts[1] + dp(6), min_height)))
    _resize(lbl)
    return lbl


class AnonymizerScreen(BoxLayout):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.orientation = "vertical"
        self.padding = 0
        self.spacing = 0
        self.input_path = None
        self.input_display_name = None
        self.output_path = None
        self.shared_uri = None
        self.processor = PDFProcessor()
        self.engine = LocalAIEngine()
        self.checkboxes = {}
        self._active_popup = None
        self._busy = False
        self._update_info = None
        self._update_state = "idle"  # idle | checking | available | downloading
        self._drop_buffer = []
        self._drop_timer = None
        self._build_ui()
        try:
            from kivy.core.window import Window
            Window.bind(on_drop_file=self.on_drop_file,
                        on_drop_end=self.on_drop_end)
        except Exception:
            pass

    # ---------- UI ----------
    def _build_ui(self):
        scroll = ScrollView(size_hint=(1, 1), do_scroll_x=False)
        content = BoxLayout(orientation="vertical", spacing=dp(8),
                            padding=dp(10), size_hint_y=None)
        content.bind(minimum_height=content.setter("height"))

        content.add_widget(_wrap_label(
            f"{APP_NAME} v{APP_VERSION}", font_size="20sp", bold=True,
            halign="center", min_height=dp(36)))
        content.add_widget(_wrap_label(
            f"Локальный ИИ: {self.engine.info()} • офлайн",
            font_size="12sp", halign="center", min_height=dp(22)))

        self.update_btn = Button(text="🔄 Проверить обновления",
                                 size_hint_y=None, height=dp(36),
                                 font_size="13sp",
                                 background_color=(0.25, 0.25, 0.25, 1))
        self.update_btn.bind(on_press=self.on_update_pressed)
        content.add_widget(self.update_btn)

        self.file_label = _wrap_label("Файл не выбран", min_height=dp(28))
        content.add_widget(self.file_label)

        btn_open = Button(text="📂 Открыть PDF", size_hint_y=None, height=dp(48))
        btn_open.bind(on_press=self.open_file_dialog)
        content.add_widget(btn_open)
        if platform != "android":
            content.add_widget(_wrap_label(
                "Совет: перетащите один или несколько PDF в окно — "
                "они будут обезличены пакетом",
                font_size="11sp", halign="center", min_height=dp(18)))

        content.add_widget(_wrap_label(
            "Что закрашивать (пустые места):", font_size="13sp",
            min_height=dp(24)))
        for typ, label in TYPE_LABELS.items():
            row = BoxLayout(orientation="horizontal", size_hint_y=None,
                            spacing=dp(4), height=dp(34))
            cb = CheckBox(active=True, size_hint_x=None, width=dp(40))
            self.checkboxes[typ] = cb
            row.add_widget(cb)
            row_lbl = _wrap_label(label, font_size="12sp", min_height=dp(32))
            row.add_widget(row_lbl)
            content.add_widget(row)

        btn_run = Button(text="Обезличить документ", size_hint_y=None,
                         height=dp(52), background_color=(0.2, 0.6, 0.3, 1))
        btn_run.bind(on_press=self.run_anonymize)
        content.add_widget(btn_run)

        self.progress = ProgressBar(max=100, value=0, size_hint_y=None, height=dp(16))
        content.add_widget(self.progress)

        self.status_label = _wrap_label("Готов к работе", min_height=dp(28))
        content.add_widget(self.status_label)

        self.results_input = TextInput(text="", multiline=True, readonly=True,
                                       size_hint_y=None, height=dp(150),
                                       font_size="12sp")
        content.add_widget(self.results_input)

        row2 = BoxLayout(orientation="horizontal", size_hint_y=None,
                         height=dp(48), spacing=dp(8))
        btn_save = Button(text="Сохранить на устройство", font_size="13sp")
        btn_save.bind(on_press=self.save_file)
        btn_share = Button(text="Поделиться", font_size="13sp")
        btn_share.bind(on_press=self.share_file)
        row2.add_widget(btn_save)
        row2.add_widget(btn_share)
        content.add_widget(row2)

        content.add_widget(_wrap_label(
            "Всё обрабатывается локально на устройстве. Интернет не нужен.",
            font_size="11sp", halign="center", min_height=dp(22)))

        scroll.add_widget(content)
        self.add_widget(scroll)

    # ---------- Файл ----------
    @staticmethod
    def _ask_pdf_tkinter():
        """Нативный диалог «Открыть PDF» (tkinter).

        Возвращает (True, path|None) если диалог отработал (None = отмена),
        иначе (False, None) — tkinter недоступен/сломан, нужен запасной путь.
        """
        try:
            import tkinter as tk
            from tkinter import filedialog
        except Exception:
            return False, None
        try:
            root = tk.Tk()
            root.withdraw()
            try:
                path = filedialog.askopenfilename(
                    title="Выберите PDF",
                    filetypes=[("PDF-файлы", "*.pdf"), ("Все файлы", "*.*")],
                )
            finally:
                try:
                    root.destroy()
                except Exception:
                    pass
            return True, (path or None)
        except Exception:
            return False, None

    def open_file_dialog(self, *args):
        if platform == "android":
            try:
                self.status_label.text = "Открываю системный выбор файла…"
                picker = _AndroidPdfPicker(self._on_android_pdf_picked)
                # держим ссылку, чтобы не собрать GC до результата
                self._picker = picker
                picker.open()
                return
            except Exception as e:
                self.status_label.text = f"Не удалось открыть пикер: {e}"
                return
        # Desktop: сначала нативный диалог (надёжно, с фильтром *.pdf)
        ok, path = self._ask_pdf_tkinter()
        if ok:
            if path:
                if not path.lower().endswith(".pdf"):
                    self.status_label.text = "Выберите файл PDF"
                    return
                self._accept_input(path, os.path.basename(path))
            return
        # Запасной путь: выбор внутри Kivy (treeview входит в сборку)
        try:
            start_dir = base_save_dir()
        except Exception:
            start_dir = "."
        chooser = FileChooserListView(path=start_dir, filters=["*.pdf"])
        popup = Popup(title="Выберите PDF", content=chooser, size_hint=(0.95, 0.95))
        chooser.bind(on_submit=lambda c, sel: self._on_file_selected(sel, popup))
        popup.open()

    def _on_android_pdf_picked(self, path, display_name):
        if not path:
            self.status_label.text = "Не удалось открыть документ (проверьте доступ к файлу)"
            return
        self._accept_input(path, display_name or os.path.basename(path))

    def _on_file_selected(self, selection, popup):
        popup.dismiss()
        if not selection:
            return
        path = selection[0]
        if not path.lower().endswith(".pdf"):
            self.status_label.text = "Выберите файл PDF"
            return
        self._accept_input(path, os.path.basename(path))

    def _accept_input(self, path, display_name=None):
        self.input_path = path
        self.input_display_name = display_name or os.path.basename(path)
        self.output_path = default_output_path(path)
        self.shared_uri = None
        self.file_label.text = f"Файл: {self.input_display_name}"
        self.status_label.text = "Файл выбран. Нажмите «Обезличить»."
        try:
            text = self.processor.preview_text(path)
            enabled = self._enabled_types()
            res = self.engine.analyze(text, enabled)
            summ = res["summary"]
            if summ:
                lines = [f"Найдено сущностей: {sum(summ.values())}"]
                for k, v in summ.items():
                    lines.append(f"• {TYPE_LABELS.get(k, k)}: {v}")
                self.results_input.text = "\n".join(lines)
            else:
                self.results_input.text = "Сущностей не найдено (или текст не извлекается)."
        except Exception as e:
            self.results_input.text = f"Ошибка чтения: {e}"

    def _enabled_types(self):
        return {t for t, cb in self.checkboxes.items() if cb.active}

    # ---------- Обезличивание ----------
    def run_anonymize(self, *args):
        if not self.input_path:
            self.status_label.text = "Сначала откройте PDF"
            return
        enabled = self._enabled_types()
        if not enabled:
            self.status_label.text = "Выберите хотя бы один тип"
            return
        if self._busy:
            self.status_label.text = "Подождите, идёт обработка…"
            return
        self._busy = True
        self.status_label.text = "Обработка..."
        self.progress.value = 0

        def worker():
            try:
                def cb(done, total):
                    Clock.schedule_once(lambda dt: setattr(self.progress, "value", (done / max(total, 1)) * 100))
                result = self.processor.process(
                    self.input_path, self.output_path, enabled, progress_callback=cb
                )
                def done_ui(dt):
                    self.progress.value = 100
                    summ = result.get("summary", {})
                    lines = [
                        f"Готово! Закрашено сущностей: {result.get('redacted', 0)}",
                        f"Страниц: {result.get('pages', 0)} • Движок: {result.get('backend', '')}",
                    ]
                    for k, v in summ.items():
                        lines.append(f"• {TYPE_LABELS.get(k, k)}: {v}")
                    lines.append(f"Файл: {self.output_path}")
                    self.results_input.text = "\n".join(lines)
                    self.status_label.text = "Готово! Можно сохранить или поделиться."
                    self._busy = False
                    # Десктоп: сразу спрашиваем, куда сохранить PDF
                    if platform != "android":
                        try:
                            if self.output_path and os.path.exists(self.output_path):
                                self.save_file()
                        except Exception:
                            pass
                Clock.schedule_once(done_ui)
            except Exception as e:
                def fail_ui(dt):
                    self.status_label.text = f"Ошибка: {e}"
                    self._busy = False
                Clock.schedule_once(fail_ui)

        threading.Thread(target=worker, daemon=True).start()

    # ---------- Сохранить ----------
    def save_file(self, *args):
        if not self.output_path or not os.path.exists(self.output_path):
            self.status_label.text = "Сначала обезличьте документ"
            return
        filename = os.path.basename(self.output_path)
        # Android: MediaStore Downloads
        if platform == "android":
            save_err = None
            try:
                uri = save_copy_android(self.output_path, filename)
            except Exception as e:
                uri = None
                save_err = str(e)
            if uri:
                self.shared_uri = uri
                self.status_label.text = f"Сохранено в Downloads: {filename}"
                return
            # fallback: приватная папка приложения + честная причина ошибки
            try:
                d = App.get_running_app().user_data_dir
                dest = os.path.join(d, filename)
                if os.path.abspath(dest) != os.path.abspath(self.output_path):
                    shutil.copy2(self.output_path, dest)
            except Exception as e:
                extra = f" (MediaStore: {save_err})" if save_err else ""
                self.status_label.text = f"Ошибка сохранения: {e}{extra}"
                return
            self.shared_uri = None
            if os.path.abspath(dest) == os.path.abspath(self.output_path):
                extra = f" Причина сбоя Downloads: {save_err}" if save_err else ""
                self.status_label.text = (
                    f"Не удалось записать в Downloads — файл остался в её папке "
                    f"приложения: {dest}.{extra}"
                )
                return
            extra = f" Причина сбоя Downloads: {save_err}" if save_err else ""
            self.status_label.text = (
                f"Не удалось записать в Downloads — файл сохранён в папке "
                f"приложения: {dest}.{extra}"
            )
            return
        # Desktop: спросить, куда сохранить
        initial_name = os.path.basename(self.output_path)
        initial_dir = os.path.dirname(self.output_path) or base_save_dir()
        ok, dest = self._ask_saveas_tkinter(initial_name, initial_dir)
        if ok:
            if not dest:
                self.status_label.text = "Сохранение отменено"
                return
            self._save_output_to(dest)
            return
        # Запасной путь: ввести полный путь внутри приложения
        self._save_as_popup_fallback(self.output_path)

    # ---------- Поделиться ----------
    def share_file(self, *args):
        if not self.output_path or not os.path.exists(self.output_path):
            self.status_label.text = "Сначала обезличьте документ"
            return
        if platform == "android":
            try:
                target = updater.as_py_str(self.shared_uri)
                if not target or not target.startswith("content://"):
                    # нет валидного content:// URI (сохранение не выполнялось
                    # или не удалось) — пробуем сохранить сейчас
                    try:
                        target = save_copy_android(self.output_path,
                                                   os.path.basename(self.output_path))
                        self.shared_uri = target
                    except Exception:
                        target = self.output_path  # file:// запасной путь
                share_file_android(target, os.path.basename(self.output_path))
                self.status_label.text = "Открыт системный диалог «Поделиться»"
                return
            except Exception as e:
                self.status_label.text = f"Поделиться не удалось: {e}"
                return
        # Desktop: открыть папку с готовым файлом
        try:
            folder = os.path.dirname(os.path.abspath(self.output_path))
            if platform == "win":
                os.startfile(folder)  # noqa
            self.status_label.text = f"Файл готов к отправке: {self.output_path}"
        except Exception as e:
            self.status_label.text = f"Файл: {self.output_path} ({e})"




    # ---------- Drag & Drop (Windows / Linux) ----------
    def on_drop_file(self, window, filename, x=0, y=0, *args):
        try:
            if isinstance(filename, bytes):
                path = filename.decode("utf-8", errors="replace")
            else:
                path = str(filename)
        except Exception:
            path = str(filename)
        path = path.strip().strip("\x00")
        if not path:
            return
        self._drop_buffer.append(path)
        # SDL2 шлёт по событию на каждый файл + on_drop_end в конце:
        # собираем пачку, небольшой запасной таймер на случай других платформ.
        if self._drop_timer is not None:
            self._drop_timer.cancel()
        self._drop_timer = Clock.schedule_once(self._flush_drops, 0.5)

    def on_drop_end(self, window, x=0, y=0, *args):
        if self._drop_timer is not None:
            self._drop_timer.cancel()
            self._drop_timer = None
        self._flush_drops()

    def _flush_drops(self, dt=None):
        self._drop_timer = None
        paths = self._drop_buffer
        self._drop_buffer = []
        pdfs = [p for p in paths if p.lower().endswith(".pdf") and os.path.isfile(p)]
        if not pdfs:
            if paths:
                self.status_label.text = "Можно перетаскивать только PDF-файлы"
            return
        if self._busy:
            self.status_label.text = "Подождите, идёт обработка…"
            return
        if len(pdfs) == 1:
            self._accept_input(pdfs[0], os.path.basename(pdfs[0]))
            return
        self._ask_batch(pdfs)

    # ---------- Пакетная обработка ----------
    def _batch_dest(self, src, folder):
        base = os.path.splitext(os.path.basename(src))[0] + "_anonymized.pdf"
        parent = folder or os.path.dirname(os.path.abspath(src))
        dest = os.path.join(parent, base)
        if not os.path.exists(dest):
            return dest
        stem = dest[:-4]
        i = 1
        while os.path.exists(f"{stem}_{i}.pdf"):
            i += 1
        return f"{stem}_{i}.pdf"

    @staticmethod
    def _ask_folder_tkinter(title):
        """(True, folder|None) — диалог сработал (None = отмена); (False, None) — tkinter недоступен."""
        try:
            import tkinter as tk
            from tkinter import filedialog
        except Exception:
            return False, None
        try:
            root = tk.Tk()
            root.withdraw()
            try:
                folder = filedialog.askdirectory(title=title)
            finally:
                try:
                    root.destroy()
                except Exception:
                    pass
            return True, (folder or None)
        except Exception:
            return False, None

    def _ask_batch(self, pdfs):
        ok, folder = self._ask_folder_tkinter(
            f"Куда сохранить {len(pdfs)} обезличенных PDF? (Отмена — рядом с оригиналами)")
        if not ok:
            # tkinter недоступен: запасной выбор папки внутри приложения
            self._folder_popup_fallback(pdfs)
            return
        if not folder:
            folder = None  # отмена → сохраняем рядом с оригиналами
        self._start_batch(pdfs, folder)

    def _folder_popup_fallback(self, pdfs):
        content = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
        content.add_widget(_wrap_label(
            "Папка для сохранения (пусто — рядом с оригиналами):",
            font_size="13sp", min_height=dp(24)))
        inp = TextInput(text="", multiline=False, size_hint_y=None, height=dp(40))
        content.add_widget(inp)
        row = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        ok_btn = Button(text="Обработать")
        row.add_widget(ok_btn)
        cancel = Button(text="Отмена")
        row.add_widget(cancel)
        content.add_widget(row)
        popup = Popup(title="Пакетная обработка", content=content,
                      size_hint=(0.9, 0.35))

        def _go(*_):
            folder = inp.text.strip() or None
            if folder and not os.path.isdir(folder):
                self.status_label.text = f"Папка не найдена: {folder}"
                return
            popup.dismiss()
            self._start_batch(pdfs, folder)

        ok_btn.bind(on_press=_go)
        cancel.bind(on_press=popup.dismiss)
        self._active_popup = popup
        popup.open()

    def _start_batch(self, pdfs, folder):
        enabled = self._enabled_types()
        if not enabled:
            self.status_label.text = "Выберите хотя бы один тип"
            return
        self._busy = True
        total = len(pdfs)
        self.progress.value = 0
        self.status_label.text = f"Пакетная обработка: 0/{total}…"
        self.results_input.text = ""

        def worker():
            results = []
            for i, src in enumerate(pdfs, 1):
                dst = self._batch_dest(src, folder)
                try:
                    result = self.processor.process(src, dst, enabled)
                    results.append((src, dst, None, result))
                except Exception as e:
                    results.append((src, dst, str(e), None))

                def progress_ui(dt, i=i):
                    self.progress.value = (i / total) * 100
                    self.status_label.text = f"Пакетная обработка: {i}/{total}…"
                Clock.schedule_once(progress_ui)
            Clock.schedule_once(lambda dt: self._batch_done(results))

        threading.Thread(target=worker, daemon=True).start()

    def _batch_done(self, results):
        self._busy = False
        self.progress.value = 100
        ok_n = sum(1 for r in results if r[2] is None)
        lines = [f"Пакет готов: {ok_n} из {len(results)} файлов."]
        for src, dst, err, result in results:
            name = os.path.basename(src)
            if err is None:
                lines.append(f"✓ {name} → {dst}")
            else:
                lines.append(f"✗ {name}: {err}")
        self.results_input.text = "\n".join(lines)
        self.status_label.text = "Пакетная обработка завершена."
        if results and results[0][2] is None and platform == "win":
            try:
                os.startfile(os.path.dirname(os.path.abspath(results[0][1])))  # noqa
            except Exception:
                pass

    # ---------- «Сохранить на устройство» ----------
    @staticmethod
    def _ask_saveas_tkinter(initial_name, initial_dir):
        """(True, path|None) — диалог отработал (None = отмена); (False, None) — tkinter недоступен."""
        try:
            import tkinter as tk
            from tkinter import filedialog
        except Exception:
            return False, None
        try:
            root = tk.Tk()
            root.withdraw()
            try:
                path = filedialog.asksaveasfilename(
                    title="Куда сохранить PDF",
                    defaultextension=".pdf",
                    filetypes=[("PDF-файлы", "*.pdf")],
                    initialfile=initial_name,
                    initialdir=initial_dir or "")
            finally:
                try:
                    root.destroy()
                except Exception:
                    pass
            return True, (path or None)
        except Exception:
            return False, None

    def _save_as_popup_fallback(self, default_dest):
        content = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
        content.add_widget(_wrap_label(
            "Полный путь для сохранения:", font_size="13sp", min_height=dp(24)))
        inp = TextInput(text=default_dest, multiline=False,
                        size_hint_y=None, height=dp(40))
        content.add_widget(inp)
        row = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        ok_btn = Button(text="Сохранить")
        row.add_widget(ok_btn)
        cancel = Button(text="Отмена")
        row.add_widget(cancel)
        content.add_widget(row)
        popup = Popup(title="Сохранить PDF", content=content,
                      size_hint=(0.9, 0.35))

        def _go(*_):
            dest = inp.text.strip()
            if not dest:
                return
            if not dest.lower().endswith(".pdf"):
                dest += ".pdf"
            popup.dismiss()
            self._save_output_to(dest)

        ok_btn.bind(on_press=_go)
        cancel.bind(on_press=popup.dismiss)
        self._active_popup = popup
        popup.open()

    def _save_output_to(self, dest):
        try:
            dest_dir = os.path.dirname(dest)
            if dest_dir and not os.path.isdir(dest_dir):
                os.makedirs(dest_dir, exist_ok=True)
            if os.path.abspath(dest) != os.path.abspath(self.output_path):
                shutil.copy2(self.output_path, dest)
            self.output_path = dest
            self.status_label.text = f"Сохранено: {dest}"
            if platform == "win":
                try:
                    os.startfile(os.path.dirname(dest) or ".")  # noqa
                except Exception:
                    pass
        except Exception as e:
            self.status_label.text = f"Ошибка сохранения: {e}"

    # ---------- Обновления ----------
    def on_update_pressed(self, *args):
        state = self._update_state
        if state in ("checking", "downloading"):
            # раньше нажатие просто игнорировалось молча — показываем, что идёт
            self.status_label.text = (
                "Проверка обновлений уже выполняется — подождите…"
                if state == "checking" else "Идёт загрузка обновления…"
            )
            return
        if state == "available":
            self._start_download()
            return
        self._check_for_updates(manual=True)

    def _check_for_updates(self, manual=False):
        if self._busy and manual:
            self.status_label.text = "Подождите, идёт обработка…"
            return
        if self._update_state == "checking":
            started = getattr(self, "_update_check_started", 0.0)
            if manual and started and time.time() - started > 45:
                # проверка «залипла» (сеть недоступна и т.п.) — начинаем заново
                self._update_state = "idle"
            elif manual:
                self.status_label.text = "Проверка обновлений уже выполняется — подождите…"
                return
            else:
                return
        self._update_state = "checking"
        self._update_check_started = time.time()
        self.update_btn.disabled = True
        self.update_btn.text = "Проверяю обновления…"
        self.status_label.text = "Проверяю обновления…"

        # failsafe: если ответ не придёт за 45 с — сбрасываем «залипшее» состояние
        def _failsafe(dt):
            if self._update_state == "checking" and \
                    time.time() - getattr(self, "_update_check_started", 0.0) >= 44:
                self._update_state = "idle"
                self.update_btn.disabled = False
                self.update_btn.text = "🔄 Проверить обновления"
                self.update_btn.background_color = (0.25, 0.25, 0.25, 1)
                self.status_label.text = (
                    "Проверка не завершилась вовремя (сеть недоступна?). "
                    "Нажмите кнопку ещё раз.")
        Clock.schedule_once(_failsafe, 45)

        def worker():
            err = None
            info = None
            try:
                info = updater.check_for_update(APP_VERSION, strict=manual)
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
            Clock.schedule_once(lambda dt: self._update_checked(info, err, manual))

        threading.Thread(target=worker, daemon=True).start()

    def _update_checked(self, info, err, manual):
        try:
            if info:
                self._update_info = info
                self._update_state = "available"
                self.update_btn.text = f"⬇ Скачать и установить {info['tag']}"
                self.update_btn.background_color = (0.85, 0.45, 0.1, 1)
                self.status_label.text = f"Доступно обновление: {info['tag']}"
                return
            self._update_state = "idle"
            self._update_info = None
            self.update_btn.text = "🔄 Проверить обновления"
            self.update_btn.background_color = (0.25, 0.25, 0.25, 1)
            if err:
                self.status_label.text = f"Не удалось проверить обновления: {err}"
            elif manual:
                self.status_label.text = f"У вас актуальная версия (v{APP_VERSION})"
        finally:
            self.update_btn.disabled = False
    def _start_download(self):
        info = self._update_info
        if not info:
            self._check_for_updates(manual=True)
            return
        app = App.get_running_app()
        dest_dir = tempfile.gettempdir() if platform != "android" else app.user_data_dir
        try:
            os.makedirs(dest_dir, exist_ok=True)
        except Exception:
            pass
        dest = os.path.join(dest_dir, info["asset_name"])
        self._update_state = "downloading"
        self._busy = True
        self.update_btn.disabled = True
        self.update_btn.text = "Скачиваю обновление… 0%"
        self.progress.value = 0
        self.status_label.text = f"Скачиваю {info['tag']}…"

        def worker():
            err = None
            try:
                updater.download_file(
                    info["url"], dest,
                    progress=lambda f: Clock.schedule_once(lambda dt: self._download_progress(f)))
            except Exception as e:
                err = str(e)
            Clock.schedule_once(lambda dt: self._download_done(dest, err))

        threading.Thread(target=worker, daemon=True).start()

    def _download_progress(self, fraction):
        self.progress.value = fraction * 100
        try:
            self.update_btn.text = f"Скачиваю обновление… {int(fraction * 100)}%"
        except Exception:
            pass

    def _download_done(self, dest, err):
        self._busy = False
        self.update_btn.disabled = False
        if err:
            self._update_state = "available"
            self.update_btn.text = f"⬇ Повторить загрузку {self._update_info['tag']}"
            self.status_label.text = f"Ошибка загрузки: {err}"
            return
        self.progress.value = 100
        if platform == "win":
            self.status_label.text = "Устанавливаю обновление и перезапускаю…"
            try:
                ok, msg = updater.apply_update_windows(dest)
            except Exception as e:
                ok, msg = False, f"Не удалось запустить установку: {e}"
            if ok:
                self.update_btn.text = "Обновление установлено — перезапуск…"
                self.status_label.text = msg
                Clock.schedule_once(lambda dt: App.get_running_app().stop(), 1.5)
            else:
                self.update_btn.text = f"⬇ Повторить загрузку {self._update_info['tag']}"
                self.status_label.text = msg
                self._update_state = "available"
            return
        if platform == "android":
            # открываем системный установщик APK
            try:
                ok, msg = updater.apply_update_android(dest, self._update_info["asset_name"])
            except Exception as e:
                ok, msg = False, f"Не удалось открыть установщик: {e}"
        else:
            # прочие платформы (Linux и т.п.): открываем страницу релиза в браузере
            ok = updater.open_url(self._update_info["url"])
            msg = "Открываю страницу релиза в браузере…" if ok else \
                "Скачайте обновление со страницы релиза: " + self._update_info["url"]
        self.status_label.text = msg
        self.update_btn.text = "🔄 Проверить обновления"
        self._update_state = "idle"

class AnonymizerApp(App):
    def build(self):
        self.title = f"{APP_NAME} v{APP_VERSION}"
        try:
            from kivy.core.window import Window
            Window.bind(on_keyboard=self._on_keyboard)
        except Exception:
            pass
        return AnonymizerScreen()

    def _on_keyboard(self, window, key, scancode, codepoint, modifier):
        # 27 — кнопка «Назад» на Android: закрываем приложение
        if key == 27:
            App.get_running_app().stop()
            return True
        return False

    def on_start(self):
        try:
            root = self.root
            if root is not None:
                root._check_for_updates(manual=False)
        except Exception:
            pass


if __name__ == "__main__":
    AnonymizerApp().run()
