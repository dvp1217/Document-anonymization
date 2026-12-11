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
from .pdf_text import extract_pages_info, rects_for_span, extract_pages_images_info, rect_display_to_raw
from .pdf_drawings import extract_ink_rects, INK_MAX_DIM, INK_MAX_AREA
from .graphics_guard import (
    anchor_zones,
    strict_intersects_any_zone,
    word_rects_from_items,
)


def _is_ink_color(col):
    """Похоже ли на чернила (синяя/фиолетовая ручка), а не на чёрную печать/таблицу."""
    if not col:
        return False
    try:
        r, g, b = col[:3]
    except Exception:
        return False
    return (b - max(r, g)) >= 0.10 and b >= 0.25 and r <= 0.75


def _cubic_extrema(p0, p1, p2, p3):
    """Точные экстремумы кубической кривой Безье внутри (0, 1) по обеим осям."""
    ts = []
    for idx in (0, 1):
        a = 3 * (3 * p1[idx] - p0[idx] - 3 * p2[idx] + p3[idx])
        b = 6 * (p0[idx] - 2 * p1[idx] + p2[idx])
        c = 3 * (p1[idx] - p0[idx])
        if abs(a) < 1e-9:
            if abs(b) > 1e-9:
                t = -c / b
                if 0 < t < 1:
                    ts.append(t)
            continue
        disc = b * b - 4 * a * c
        if disc < 0:
            continue
        sq = disc ** 0.5
        for t in ((-b + sq) / (2 * a), (-b - sq) / (2 * a)):
            if 0 < t < 1:
                ts.append(t)
    return ts


def _cubic_point(p0, p1, p2, p3, t):
    mt = 1 - t
    return (mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t ** 3 * p3[0],
            mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t ** 3 * p3[1])


def _drawing_bounds(d):
    """Точный bbox векторного элемента (как в pdf_drawings): кривые по экстремумам,
    а не по выпуклому многоугольнику контрольных точек."""
    xs, ys = [], []
    def _pt(p):
        if hasattr(p, "x"):
            return (p.x, p.y)
        return (p[0], p[1])

    for it in d.get("items", []):
        kind = it[0] if it else None
        if kind == "l":
            pts = [_pt(it[1]), _pt(it[2])]
        elif kind == "c":
            p0, p1, p2, p3 = [_pt(it[i]) for i in (1, 2, 3, 4)]
            pts = [p0, p3] + [_cubic_point(p0, p1, p2, p3, t)
                              for t in _cubic_extrema(p0, p1, p2, p3)]
        elif kind == "re":
            r = it[1]
            xs += [r.x0, r.x1]; ys += [r.y0, r.y1]
            continue
        elif kind == "qu":
            q = it[1]
            try:
                r = q.rect
                xs += [r.x0, r.x1]; ys += [r.y0, r.y1]
            except Exception:
                pass
            continue
        elif kind == "pil":
            continue
        else:
            continue
        xs += [p[0] for p in pts]
        ys += [p[1] for p in pts]
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


# Порог «маленького» изображения: доля от площади страницы. Логотипы,
# печати, подписи (≤10% площади) удаляем; планы, карты, сканы (20%+)
# сохраняем — на них лежат технические подписи и обозначения.
# Пороги «чёрнил» (INK_MAX_DIM, INK_MAX_AREA) — в pdf_drawings.
IMAGE_MAX_FRAC = 0.10


def _signature_zones_fitz(page, pad=60.0):
    """Зоны подписи на странице (pymupdf, display coords): кластеры якорей.

    Вызывать ДО apply_redactions, иначе слово «Подпись» уже удалено.
    """
    try:
        words = page.get_text("words") or []
    except Exception:
        return []
    word_rects = [(w[0], w[1], w[2], w[3], w[4]) for w in words]
    try:
        return anchor_zones(word_rects, pad=pad)
    except Exception:
        return []


def _is_sheet_page(w, h):
    """Похоже ли на чертёжный лист (площадь ≥ ~A3).

    Голубые чернильные штрихи вырезаем строго в зоне штампа только на
    чертёжных листах. На офисных/титульных страницах (A4/A3-портрет)
    действует глобальное правило v1.0.9 — иначе подписи вне штампа
    (титульный лист, блок утверждения) остаются в файле.
    """
    try:
        return abs(float(w) * float(h)) > 900_000
    except Exception:
        return False


def _image_rects(page):
    """Небольшие изображения (логотипы, печати, подписи-картинки).

    Крупные изображения (планы, карты, скан-страницы, > IMAGE_MAX_FRAC
    площади страницы) не возвращаются — они остаются в документе.
    """
    import pymupdf as fitz
    rects = []
    page_area = abs(page.rect.width * page.rect.height)
    try:
        for info in page.get_image_info():
            bbox = info.get("bbox") if isinstance(info, dict) else None
            if not bbox:
                continue
            try:
                r = fitz.Rect(bbox)
            except Exception:
                continue
            if r.width < 2 or r.height < 2:
                continue
            if page_area and (r.width * r.height) > IMAGE_MAX_FRAC * page_area:
                continue
            rects.append(r)
    except Exception:
        pass
    return rects


def _ink_rects(page, zones=None):
    """Компактные «чернильные» векторные элементы — только внутри штампа.

    zones=None — без сужения (совместимость). Иначе чернила вырезаются
    только в зоне блока подписи; zones=[] (штампа на странице нет) —
    векторная графика не трогается вообще: на детальных листах синяя
    CAD-графика (дуги, рисеры, раскрывы) не является подписью.
    Крупные синие фигуры не трогаем в любом случае.
    """
    import pymupdf as fitz
    rects = []
    try:
        for d in page.get_drawings():
            if _is_ink_color(d.get("color")) or _is_ink_color(d.get("fill")):
                b = _drawing_bounds(d)
                if b:
                    r = fitz.Rect(b[0], b[1], b[2], b[3])
                else:
                    r = fitz.Rect(d.get("rect"))
                if r.width <= 1.5 or r.height <= 1.5:
                    continue
                if max(r.width, r.height) > INK_MAX_DIM:
                    continue
                if r.width * r.height > INK_MAX_AREA:
                    continue
                if zones is not None and not strict_intersects_any_zone(
                    (r.x0, r.y0, r.width, r.height), zones
                ):
                    continue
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
            # зоны штампа считаем ДО удаления текста: слово «Подпись»
            # после apply_redactions исчезает, и цепочку якорей не собрать.
            # Только на чертёжных листах (площадь ≥ A3): на A4-страницах
            # (титульный/утверждающий блоки) правило глобальное, иначе
            # подписи вне штампа останутся.
            if _is_sheet_page(page.rect.width, page.rect.height):
                zones = _signature_zones_fitz(page)
            else:
                zones = None
            # один TextPage на страницу (иначе каждая get_text/search_for
            # пересобирает страницу текста заново — основная невидимая работа)
            tp = page.get_textpage()
            text = page.get_text("text", textpage=tp)
            entities = self.engine.detect(text, enabled_types)
            page_pending = 0
            for ent in entities:
                needle = re.sub(r"\s+", " ", ent.text).strip()
                rects = page.search_for(needle, textpage=tp)
                if not rects:
                    for part in re.split(r"\n+", ent.text):
                        part = re.sub(r"\s+", " ", part).strip()
                        if len(part) >= 2:
                            rects += page.search_for(part, textpage=tp)
                if not rects:
                    for word in needle.split():
                        if len(word) >= 4:
                            rects.extend(page.search_for(word, textpage=tp))
                for r in rects:
                    page.add_redact_annot(r, fill=(1, 1, 1))
                page_pending += len(rects)
                if rects:
                    total_entities.append(ent)
            # Проход 1: удаляем только текст сущностей, графику и изображения не трогаем.
            # Если на странице не добавлено ни одной аннотации — проход пропускаем.
            if page_pending:
                page.apply_redactions(
                    images=fitz.PDF_REDACT_IMAGE_NONE,
                    graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                    text=fitz.PDF_REDACT_TEXT_REMOVE,
                )
            # эмблемы/логотипы (небольшие изображения) и «чернильные» подписи
            if graphics_on:
                imgs = _image_rects(page)
                inks = _ink_rects(page, zones=zones)
                # Проход 2а: удаляем только небольшие изображения (логотипы,
                # печати, картинки-подписи). Крупные (планы, карты, сканы)
                # сохраняем целиком — на них технические подписи и обозначения.
                if imgs:
                    for r in imgs:
                        page.add_redact_annot(r, fill=(1, 1, 1))
                    graphics_total += len(imgs)
                    page.apply_redactions(
                        images=fitz.PDF_REDACT_IMAGE_REMOVE,
                        graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                        text=fitz.PDF_REDACT_TEXT_REMOVE,
                    )
                # Проход 2б: удаляем только компактные «чернильные» подписи.
                # images=NONE — пересекающиеся крупные изображения не трогаем
                # (синяя подпись поверх плана не удаляет план).
                # zones сужают вырезание векторных чернил до штампа (только
                # чертёжные листы); на A4-страницах zones=None — глобально,
                # на листе без штампа zones=[] — векторную графику не трогаем.
                if inks:
                    for r in inks:
                        page.add_redact_annot(r, fill=(1, 1, 1))
                    graphics_total += len(inks)
                    page.apply_redactions(
                        images=fitz.PDF_REDACT_IMAGE_NONE,
                        graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                        text=fitz.PDF_REDACT_TEXT_REMOVE,
                    )
                    # гарантированный белый слой поверх: redaction не трогает
                    # содержимое Form XObject, а подпись может лежать внутри
                    for r in inks:
                        try:
                            page.draw_rect(r, color=None, fill=(1, 1, 1), overlay=True)
                        except Exception:
                            pass
            if progress_callback:
                progress_callback(pno + 1, pages)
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
                    page_area = w * h
                    for obj in page.get_objects():
                        try:
                            if obj.get_type() == pdfium_c.FPDF_PAGEOBJ_IMAGE:
                                l, b, r, t = obj.get_bounds()
                                iw, ih = abs(r - l), abs(t - b)
                                # Крупные изображения (планы, карты, сканы)
                                # сохраняем — порог как в PyMuPDF-бэкенде.
                                if page_area > 0 and iw * ih > IMAGE_MAX_FRAC * page_area:
                                    continue
                                rects.append((min(l, r), min(b, t), iw, ih))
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
                    if not ink_rects:
                        continue
                    # зоны штампа — только на чертёжных листах (площадь ≥ A3);
                    # на A4/титульных станицах правило глобальное (v1.0.9),
                    # иначе подписи вне штампа останутся в файле.
                    # размеры — ИМЕННО ЭТОЙ страницы, а не последней в цикле
                    # page_info хранит 4-тупл (items, text, w, h)
                    dims = page_info.get(pno2)
                    if dims:
                        pw, ph = dims[2], dims[3]
                    else:
                        pw, ph = w, h
                    if _is_sheet_page(pw, ph):
                        z = []
                        info2 = page_info.get(pno2)
                        if info2:
                            try:
                                z = anchor_zones(word_rects_from_items(info2[0]))
                            except Exception:
                                z = []
                        keep = [r for r in ink_rects if strict_intersects_any_zone(r, z)]
                    else:
                        keep = list(ink_rects)
                    if keep:
                        # запас под толщину пера и сглаживание
                        page_ink[pno2] = [(x - 2.5, y - 2.5, w + 5, h + 5)
                                          for (x, y, w, h) in keep]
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
                # Крупные изображения (планы, карты, сканы) не закрашиваем —
                # порог тот же, что в PyMuPDF-бэкенде (IMAGE_MAX_FRAC).
                page_area = w * h
                imgs = [r for r in page_images.get(pno, [])
                        if page_area <= 0 or (r[2] * r[3]) <= IMAGE_MAX_FRAC * page_area]
                gfx_rects = imgs + page_ink.get(pno, [])
                rects.extend(gfx_rects)
                if gfx_rects:
                    summary["graphics"] = summary.get("graphics", 0) + len(gfx_rects)

            # pypdf 7.x: мержить можно только страницу, привязанную к writer
            writer.add_page(page)
            if rects:
                mb = page.mediabox
                ox, oy = float(mb.left), float(mb.bottom)
                raw_w, raw_h = float(mb.right) - ox, float(mb.top) - oy
                rotation = int(page.get("/Rotate", 0) or 0) % 360
                # зоны штампа в RAW-координатах для «чернильного» прохода:
                # на листе с зонами выкрашиваются только они; без штампа —
                # графика не трогается; на A4 — глобально (None)
                draw_zones = None
                if graphics_on and _is_sheet_page(w, h):
                    draw_zones = []
                    try:
                        z_disp = anchor_zones(word_rects_from_items(items))
                    except Exception:
                        z_disp = []
                    for z in z_disp:
                        try:
                            zx, zy, zw, zh = rect_display_to_raw(z, raw_w, raw_h, rotation)
                            draw_zones.append((zx + ox, zy + oy, zw, zh))
                        except Exception:
                            continue
                raw_rects = []
                for (x, y, rw, rh) in rects:
                    rx, ry, rrw, rrh = rect_display_to_raw((x, y, rw, rh), raw_w, raw_h, rotation)
                    raw_rects.append((rx + ox, ry + oy, rrw, rrh))
                # сначала выбрасываем сам текст из потоков содержимого,
                # потом закрываем остаток белым оверлеем
                try:
                    from .pdf_scrub import scrub_text_outside_rects
                    scrub_text_outside_rects(reader, writer.pages[pno], raw_rects,
                                             entity_texts=[ent.text for ent in entities],
                                             raw_zones=draw_zones)
                except Exception:
                    pass
                overlay_bytes = build_overlay_pdf(raw_rects, raw_w, raw_h)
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
