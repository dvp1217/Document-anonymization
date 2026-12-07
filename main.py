# -*- coding: utf-8 -*-
"""Document Anonymizer v1.0.0 — обезличивание PDF локально.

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
from kivy.uix.gridlayout import GridLayout
from kivy.clock import Clock
from kivy.utils import platform

from anonymizer.pdf_processor import PDFProcessor
from anonymizer.ai_engine import LocalAIEngine

APP_NAME = "Document Anonymizer"
APP_VERSION = "1.0.0"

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
            from kivy.utils import platform as _p  # noqa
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


class AnonymizerScreen(BoxLayout):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.orientation = "vertical"
        self.padding = 10
        self.spacing = 8
        self.input_path = None
        self.output_path = None
        self.shared_uri = None
        self.processor = PDFProcessor()
        self.engine = LocalAIEngine()
        self.checkboxes = {}
        self._build_ui()

    def _build_ui(self):
        self.add_widget(Label(
            text=f"{APP_NAME} v{APP_VERSION}",
            size_hint_y=None, height=36, font_size="20sp", bold=True,
        ))
        self.add_widget(Label(
            text=f"Локальный ИИ: {self.engine.info()} • офлайн",
            size_hint_y=None, height=24, font_size="12sp",
        ))

        self.file_label = Label(text="Файл не выбран", size_hint_y=None, height=30)
        self.add_widget(self.file_label)
        btn_open = Button(text="📂 Открыть PDF", size_hint_y=None, height=48)
        btn_open.bind(on_press=self.open_file_dialog)
        self.add_widget(btn_open)

        self.add_widget(Label(text="Что закрашивать (пустые места):", size_hint_y=None, height=24))
        grid = GridLayout(cols=2, size_hint_y=None, height=150)
        for typ, label in TYPE_LABELS.items():
            row = BoxLayout(orientation="horizontal", size_hint_y=None, height=24)
            cb = CheckBox(active=True, size_hint_x=None, width=30)
            self.checkboxes[typ] = cb
            row.add_widget(cb)
            row.add_widget(Label(text=label, halign="left"))
            grid.add_widget(row)
        self.add_widget(grid)

        btn_run = Button(text="Обезличить документ", size_hint_y=None, height=52, background_color=(0.2, 0.6, 0.3, 1))
        btn_run.bind(on_press=self.run_anonymize)
        self.add_widget(btn_run)

        self.progress = ProgressBar(max=100, value=0, size_hint_y=None, height=16)
        self.add_widget(self.progress)

        self.status_label = Label(text="Готов к работе", size_hint_y=None, height=30)
        self.add_widget(self.status_label)

        self.results_input = TextInput(text="", multiline=True, readonly=True, size_hint_y=None, height=140)
        self.add_widget(self.results_input)

        row2 = BoxLayout(orientation="horizontal", size_hint_y=None, height=48, spacing=8)
        btn_save = Button(text="Сохранить на устройство")
        btn_save.bind(on_press=self.save_file)
        btn_share = Button(text="Поделиться")
        btn_share.bind(on_press=self.share_file)
        row2.add_widget(btn_save)
        row2.add_widget(btn_share)
        self.add_widget(row2)

        self.add_widget(Label(
            text="Всё обрабатывается локально на устройстве. Интернет не нужен.",
            size_hint_y=None, height=24, font_size="11sp",
        ))

    # ---------- Файл ----------
    def open_file_dialog(self, *args):
        try:
            start_dir = base_save_dir()
        except Exception:
            start_dir = "."
        chooser = FileChooserListView(path=start_dir, filters=["*.pdf"])
        popup = Popup(title="Выберите PDF", content=chooser, size_hint=(0.95, 0.95))
        chooser.bind(on_submit=lambda c, sel: self._on_file_selected(sel, popup))
        popup.open()

    def _on_file_selected(self, selection, popup):
        popup.dismiss()
        if not selection:
            return
        path = selection[0]
        if not path.lower().endswith(".pdf"):
            self.status_label.text = "Выберите файл PDF"
            return
        self.input_path = path
        self.output_path = default_output_path(path)
        self.shared_uri = None
        self.file_label.text = f"Файл: {os.path.basename(path)}"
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
        return AnonymizerScreen()


if __name__ == "__main__":
    AnonymizerApp().run()
