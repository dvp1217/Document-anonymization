# -*- coding: utf-8 -*-
"""Обработка PDF: поиск сущностей и закрашивание белыми прямоугольниками.

Backend 1 (основной, Windows/Linux): PyMuPDF — нативные redaction-аннотации.
Backend 2 (Android, лучший): pypdfium2 — растеризация страниц в изображения
и закрашивание белым; текст исчезает полностью (сильная анонимизация).
Backend 3 (Android, основной/запасной): pdfminer.six + pypdf,
векторный белый оверлей. Backend 2 используется только если libpdfium
нативно совместима (на чистом ARM-Android колёса x86_64 — откат на Backend 3).
"""
import io
import os

from .ai_engine import LocalAIEngine
from .pdf_overlay import build_overlay_pdf
from .pdf_text import extract_pages_info, rects_for_span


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
            pass
        try:
            import pypdfium2 as pdfium
            probe = pdfium.PdfDocument(input_path)  # грузит нативную libpdfium
            probe.close()
            return self._process_raster(input_path, output_path, enabled_types, progress_callback)
        except Exception:
            return self._process_fallback(input_path, output_path, enabled_types, progress_callback)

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
            for ent in entities:
                rects = page.search_for(ent.text)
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

    # ---------- Backend 2: pypdfium2 (растеризация, сильная анонимизация) ----------
    def _process_raster(self, input_path, output_path, enabled_types, progress_callback, scale=200 / 72):
        import pypdfium2 as pdfium
        from PIL import ImageDraw

        total = 0
        summary = {}
        page_info = {pno: (items, text, w, h)
                     for pno, items, text, w, h in extract_pages_info(input_path)}

        doc = pdfium.PdfDocument(input_path)
        pages = len(doc)
        images = []
        for pno in range(pages):
            items, text, w, h = page_info.get(pno, ([], "", 1, 1))
            entities = self.engine.detect(text, enabled_types)
            rects = []
            for ent in entities:
                rects.extend(rects_for_span(items, ent.start, ent.end))
                total += 1
                summary[ent.type] = summary.get(ent.type, 0) + 1

            page = doc[pno]
            bitmap = page.render(scale=scale)
            img = bitmap.to_pil().convert("RGB")
            if rects:
                draw = ImageDraw.Draw(img)
                sx = img.width / max(w, 1)
                sy = img.height / max(h, 1)
                for (x, y, rw, rh) in rects:
                    # PDF y (снизу вверх) -> PIL y (сверху вниз)
                    top = img.height - (y + rh) * sy
                    draw.rectangle([x * sx, top, (x + rw) * sx, top + rh * sy],
                                   fill=(255, 255, 255))
            images.append(img)
            if progress_callback:
                progress_callback(pno + 1, pages)
        doc.close()
        os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
        if images:
            images[0].save(output_path, "PDF", save_all=True, append_images=images[1:])
        return {
            "pages": pages,
            "redacted": total,
            "summary": summary,
            "backend": "pypdfium2 (изображения, текст удалён)",
            "output": output_path,
        }

    # ---------- fallback: pdfminer.six + pypdf ----------
    def _process_fallback(self, input_path, output_path, enabled_types, progress_callback):
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(input_path)
        writer = PdfWriter()
        total = 0
        summary = {}
        pages = len(reader.pages)

        # pdfium обрабатывает документ целиком — собираем инфо по страницам
        page_info = {}
        for pno, items, text, w, h in extract_pages_info(input_path):
            page_info[pno] = (items, text, w, h)

        for pno, page in enumerate(reader.pages):
            info = page_info.get(pno)
            if info:
                items, text, w, h = info
            else:
                items, text, w, h = [], "", float(page.mediabox.width), float(page.mediabox.height)

            entities = self.engine.detect(text, enabled_types)
            rects = []
            for ent in entities:
                rects.extend(rects_for_span(items, ent.start, ent.end))
                total += 1
                summary[ent.type] = summary.get(ent.type, 0) + 1

            # pypdf 7.x: мержить можно только страницу, привязанную к writer
            writer.add_page(page)
            if rects:
                overlay_bytes = build_overlay_pdf(rects, w, h)
                overlay_page = PdfReader(io.BytesIO(overlay_bytes)).pages[0]
                writer.pages[pno].merge_page(overlay_page)
            if progress_callback:
                progress_callback(pno + 1, pages)

        os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
        with open(output_path, "wb") as f:
            writer.write(f)
        return {
            "pages": pages,
            "redacted": total,
            "summary": summary,
            "backend": "pdfminer.six+pypdf (fallback)",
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
            text = ""
            for pno, items, ptext, w, h in extract_pages_info(input_path):
                text += ptext + "\n"
                if len(text) >= max_chars:
                    break
            return text[:max_chars]
