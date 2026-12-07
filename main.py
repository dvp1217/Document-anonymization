# -*- coding: utf-8 -*-
"""Document Anonymizer v1.0.2 — обезличивание PDF локально.

Функции:
  1. Открыть PDF, закрасить белым (пустые места) подписи, ФИО, организации
     и реквизиты, города, улицы.
  2. Сохранить на устройство + поделиться (Android Intent / Windows Explorer).
  3. Работает локально, локальный ИИ (без интернета).

Запуск: python main.py
"""
import os
import sys
import shutil
import threading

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

APP_NAME = "Document Anonymizer"
APP_VERSION = "1.0.2"

TYPE_LABELS = {
    "fio": "ФИО (имена, фамилии)",
    "org": "Организации и их названия",
    "requisites": "Реквизиты (ИНН, ОГРН, счета, паспорта)",
    "city": "Города",
    "street": "Улицы и адреса",
    "signature": "Подписи",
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
    """Сохранить копию в Downloads через MediaStore (API 29+).

    Возвращает (content_uri_string | None). При любой ошибке — None.
    """
    try:
        from jnius import autoclass
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        context = PythonActivity.mActivity
        ContentValues = autoclass("android.content.ContentValues")
        MediaStore = autoclass("android.provider.MediaStore")
        resolver = context.getContentResolver()

        values = ContentValues()
        values.put("display_name", filename)
        values.put("mime_type", "application/pdf")
        values.put("relative_path", "Download/")
        uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
        if uri is None:
            return None
        out = resolver.openOutputStream(uri)
        if out is None:
            return None
        try:
            with open(src_path, "rb") as f:
                shutil.copyfileobj(f, out)
        finally:
            out.close()
        return uri.toString()
    except Exception:
        return None


def share_file_android(content_uri, filename):
    """Открыть системный диалог «Поделиться» с PDF."""
    from jnius import autoclass
    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    context = PythonActivity.mActivity
    Intent = autoclass("android.content.Intent")
    Uri = autoclass("android.net.Uri")

    intent = Intent(Intent.ACTION_SEND)
    intent.setType("application/pdf")
    if content_uri and content_uri.startswith("content://"):
        uri = Uri.parse(content_uri)
        intent.putExtra(Intent.EXTRA_STREAM, uri)
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    else:
        # fallback: файловая URI (может не сработать на Android 7+)
        file_path = os.path.abspath(content_uri)
        uri = Uri.parse("file://" + file_path)
        intent.putExtra(Intent.EXTRA_STREAM, uri)
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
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
        self._build_ui()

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

        self.file_label = _wrap_label("Файл не выбран", min_height=dp(28))
        content.add_widget(self.file_label)

        btn_open = Button(text="📂 Открыть PDF", size_hint_y=None, height=dp(48))
        btn_open.bind(on_press=self.open_file_dialog)
        content.add_widget(btn_open)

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
            self.status_label.text = "Файл не выбран"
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
        self.status_label.text = "Обработка..."
        self.progress.value = 0

        def worker():
            try:
                def cb(done, total):
                    Clock.schedule_once(lambda dt: setattr(self.progress, "value", (done / max(total, 1)) * 100))
                result = self.processor.process(
                    self.input_path, self.output_path, enabled, progress_callback=cb
                )
                def done_ui():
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
                Clock.schedule_once(done_ui)
            except Exception as e:
                Clock.schedule_once(lambda dt: setattr(self.status_label, "text", f"Ошибка: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    # ---------- Сохранить ----------
    def save_file(self, *args):
        if not self.output_path or not os.path.exists(self.output_path):
            self.status_label.text = "Сначала обезличьте документ"
            return
        filename = os.path.basename(self.output_path)
        # Android: MediaStore Downloads
        if platform == "android":
            uri = save_copy_android(self.output_path, filename)
            if uri:
                self.shared_uri = uri
                self.status_label.text = f"Сохранено в Downloads: {filename}"
                return
            # fallback: приватная папка приложения
            try:
                d = App.get_running_app().user_data_dir
                dest = os.path.join(d, filename)
                shutil.copy2(self.output_path, dest)
                self.status_label.text = f"Сохранено: {dest}"
                return
            except Exception as e:
                self.status_label.text = f"Ошибка сохранения: {e}"
                return
        # Desktop: ~/Downloads
        try:
            dest_dir = base_save_dir()
            dest = os.path.join(dest_dir, filename)
            if os.path.abspath(dest) != os.path.abspath(self.output_path):
                shutil.copy2(self.output_path, dest)
            self.status_label.text = f"Сохранено: {dest}"
            if platform == "win":
                os.startfile(dest_dir)  # noqa
        except Exception as e:
            self.status_label.text = f"Ошибка сохранения: {e}"

    # ---------- Поделиться ----------
    def share_file(self, *args):
        if not self.output_path or not os.path.exists(self.output_path):
            self.status_label.text = "Сначала обезличьте документ"
            return
        if platform == "android":
            try:
                share_file_android(self.shared_uri or self.output_path,
                                   os.path.basename(self.output_path))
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


class AnonymizerApp(App):
    def build(self):
        self.title = f"{APP_NAME} v{APP_VERSION}"
        return AnonymizerScreen()


if __name__ == "__main__":
    AnonymizerApp().run()
