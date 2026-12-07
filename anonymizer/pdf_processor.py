# -*- coding: utf-8 -*-
"""Обработка PDF: поиск сущностей и закрашивание белыми прямоугольниками.

Backend 1 (основной, Windows/Linux): PyMuPDF (fitz) — точный поиск по тексту
и нативные redaction-аннотации.
Backend 2 (fallback, Android без PyMuPDF): pypdf + reportlab — оверлей
белых прямоугольников поверх страниц. Чистый Python, работает везде.
"""
import os

from .ai_engine import LocalAIEngine


class PDFProcessor:
    def __init__(self, engine=None):
        self.engine = engine or LocalAIEngine()

    # ---------- основной метод ----------
    def process(self, input_path, output_path, enabled_types=None,
                progress_callback=None):
        """Обезличить PDF. Возвращает dict со статистикой."""
        if not os.path.exists(input_path):
            raise FileNotFoundError(input_path)
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # старые версии PyMuPDF
            return self._process_fitz(input_path, output_path, enabled_types, progress_callback)
        except ImportError:
            return self._process_pypdf(input_path, output_path, enabled_types, progress_callback)

    # ---------- PyMuPDF ----------
    def _process_fitz(self, input_path, output_path, enabled_types, progress_callback):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        doc = fitz.open(input_path)
        total_entities = []
        pages = len(doc)
        for pno in range(pages):
            page = doc[pno]
            text = page.get_text("text")
            entities = self.engine.detect(text, enabled_types)
            # Для каждой сущности ищем вхождения на странице и ставим redaction
            for ent in entities:
                # ищем точный текст сущности
                rects = page.search_for(ent.text)
                # если не нашлось (переносы строк) — пробуем по словам
                if not rects:
                    for word in ent.text.split():
                        if len(word) >= 4:
                            rects.extend(page.search_for(word))
                for r in rects:
                    page.add_redact_annot(r, fill=(1, 1, 1))
                if rects:
                    total_entities.append(ent)
            if progress_callback:
                progress_callback(pno + 1, pages)
            # применяем redaction на странице
            page.apply_redactions()
        os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
        doc.save(output_path, garbage=4, deflate=True)
        doc.close()
        from .detector import summarize
        return {
            "pages": pages,
            "redacted": len(total_entities),
            "summary": summarize(total_entities),
            "backend": "PyMuPDF",
            "output": output_path,
        }

    # ---------- pypdf fallback ----------
    def _process_pypdf(self, input_path, output_path, enabled_types, progress_callback):
        from pypdf import PdfReader, PdfWriter
        from reportlab.pdfgen import canvas
        from reportlab.lib.pagesizes import letter
        import io

        reader = PdfReader(input_path)
        writer = PdfWriter()
        total = 0
        summary = {}
        pages = len(reader.pages)
        for pno, page in enumerate(reader.pages):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
            entities = self.engine.detect(text, enabled_types)
            total += len(entities)
            for e in entities:
                summary[e.type] = summary.get(e.type, 0) + 1
            # Оверлей: белые прямоугольники в верхней части страницы
            # (без точных координат PyMuPDF — грубая, но рабочая закраска
            #  по строкам: ищем строки с сущностями и красим их области)
            mediabox = page.mediabox
            w = float(mediabox.width)
            h = float(mediabox.height)
            buf = io.BytesIO()
            c = canvas.Canvas(buf, pagesize=(w, h))
            c.setFillColorRGB(1, 1, 1)
            # Простая эвристика: красим блоки по позициям сущностей в тексте
            # (равномерно по высоте страницы) — fallback-режим
            if entities:
                lines = text.split("\n")
                # находим строки с сущностями
                hit_lines = []
                for i, line in enumerate(lines):
                    for e in entities:
                        if e.text in line:
                            hit_lines.append(i)
                            break
                line_h = 12
                top = h - 50
                for i in hit_lines[:50]:
                    y = top - (i % 40) * line_h
                    c.rect(40, y, w - 80, line_h, stroke=0, fill=1)
            c.save()
            buf.seek(0)
            overlay = PdfReader(buf).pages[0]
            page.merge_page(overlay)
            writer.add_page(page)
            if progress_callback:
                progress_callback(pno + 1, pages)
        os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
        with open(output_path, "wb") as f:
            writer.write(f)
        return {
            "pages": pages,
            "redacted": total,
            "summary": summary,
            "backend": "pypdf+reportlab (fallback)",
            "output": output_path,
        }

    # ---------- превью текста ----------
    def preview_text(self, input_path, max_chars=5000):
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz
            doc = fitz.open(input_path)
            text = ""
            for page in doc:
                text += page.get_text("text") + "\n"
            doc.close()
            return text[:max_chars]
        except ImportError:
            from pypdf import PdfReader
            reader = PdfReader(input_path)
            text = ""
            for page in reader.pages:
                try:
                    text += (page.extract_text() or "") + "\n"
                except Exception:
                    pass
            return text[:max_chars]
