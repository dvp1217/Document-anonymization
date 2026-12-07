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
import re

from .ai_engine import LocalAIEngine
from .pdf_overlay import build_overlay_pdf
from .pdf_text import extract_pages_info, rects_for_span, extract_pages_images_info
from .pdf_drawings import extract_ink_rects


def _is_ink_color(col):
    """Похоже ли на чернила (синяя/фиолетовая ручка), а не на чёрную печать/таблицу."""
    if not col:
        return False
    try:
        r, g, b = col[:3]
    except Exception:
        return False
    return (b - max(r, g)) >= 0.10 and b >= 0.25 and r <= 0.75


def _graphics_rects(page):
    """Ключевые графические элементы (эмблемы, подписи-чёрнила) на странице."""
    rects = []
    try:
        for info in page.get_image_info():
            bbox = info.get("bbox") if isinstance(info, dict) else None
            if not bbox:
                continue
            try:
                import pymupdf as fitz
                r = fitz.Rect(bbox)
            except Exception:
                continue
            if r.width >= 2 and r.height >= 2:
                rects.append(r)
    except Exception:
        pass
    try:
        for d in page.get_drawings():
            if _is_ink_color(d.get("color")) or _is_ink_color(d.get("fill")):
                try:
                    import pymupdf as fitz
                    r = fitz.Rect(d.get("rect"))
                except Exception:
                    continue
                if r.width > 1.5 and r.height > 1.5:
                    rects.append(r)
    except Exception:
        pass
    return rects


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
        graphics_total = 0
        graphics_on = not enabled_types or "graphics" in enabled_types
        for pno in range(pages):
            page = doc[pno]
            text = page.get_text("text")
            entities = self.engine.detect(text, enabled_types)
            for ent in entities:
                needle = re.sub(r"\s+", " ", ent.text).strip()
                rects = page.search_for(needle)
                if not rects:
                    for part in re.split(r"\n+", ent.text):
                        part = re.sub(r"\s+", " ", part).strip()
                        if len(part) >= 2:
                            rects += page.search_for(part)
                if not rects:
                    for word in needle.split():
                        if len(word) >= 4:
                            rects.extend(page.search_for(word))
                for r in rects:
                    page.add_redact_annot(r, fill=(1, 1, 1))
                if rects:
                    total_entities.append(ent)
            # эмблемы/логотипы (изображения) и «чернильные» графические элементы
            if graphics_on:
                gfx = _graphics_rects(page)
                for r in gfx:
                    page.add_redact_annot(r, fill=(1, 1, 1))
                graphics_total += len(gfx)
            if progress_callback:
                progress_callback(pno + 1, pages)
            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_REMOVE,
                graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                text=fitz.PDF_REDACT_TEXT_REMOVE,
            )
        os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
        doc.save(output_path, garbage=4, deflate=True)
        doc.close()
        from .detector import summarize
        summary = summarize(total_entities)
        if graphics_on and graphics_total:
            summary["graphics"] = graphics_total
        return {
            "pages": pages,
            "redacted": len(total_entities),
            "summary": summary,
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
            if enabled_types and "graphics" in enabled_types:
                try:
                    from pypdfium2 import raw as pdfium_c
                    for obj in page.get_objects():
                        try:
                            if obj.get_type() == pdfium_c.FPDF_PAGEOBJ_IMAGE:
                                l, b, r, t = obj.get_bounds()
                                rects.append((min(l, r), min(b, t),
                                              abs(r - l), abs(t - b)))
                        except Exception:
                            continue
                except Exception:
                    pass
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

        graphics_on = not enabled_types or "graphics" in enabled_types
        page_images = {}
        page_ink = {}
        if graphics_on:
            try:
                for pno2, img_rects in extract_pages_images_info(input_path):
                    if img_rects:
                        # небольшой запас по краям картинки
                        page_images[pno2] = [(x - 2, y - 2, w + 4, h + 4)
                                             for (x, y, w, h) in img_rects]
            except Exception:
                page_images = {}
            try:
                for pno2, ink_rects in extract_ink_rects(input_path):
                    if ink_rects:
                        # запас под толщину пера и сглаживание
                        page_ink[pno2] = [(x - 2.5, y - 2.5, w + 5, h + 5)
                                          for (x, y, w, h) in ink_rects]
            except Exception:
                page_ink = {}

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
            if graphics_on:
                gfx_rects = page_images.get(pno, []) + page_ink.get(pno, [])
                rects.extend(gfx_rects)
                if gfx_rects:
                    summary["graphics"] = summary.get("graphics", 0) + len(gfx_rects)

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
