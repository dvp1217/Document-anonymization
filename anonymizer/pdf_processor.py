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


def _rot_rect(rect, mat):
    """Повернуть rect матрицей mat (raw -> display и обратно)."""
    import pymupdf as fitz
    p0 = fitz.Point(rect.x0, rect.y0) * mat
    p1 = fitz.Point(rect.x1, rect.y1) * mat
    return fitz.Rect(p0, p1).normalize()


def _slot_h(per_hits):
    """«Толщина» строки: медиана min(сторон) прямоугольников каждого фрагмента
    сущности, затем максимум по фрагментам. Разрядка в логотипе даёт
    щепки-прямоугольники, которые не должны занижать порог связности."""
    best = 0.0
    for hits in per_hits:
        dims = []
        for r in hits:
            w, h = r.x1 - r.x0, r.y1 - r.y0
            if w > 0 and h > 0:
                dims.append(min(w, h))
        if dims:
            dims.sort()
            best = max(best, dims[len(dims) // 2])
    return max(best, 4.0)


def _coherent_hits(per_hits, max_jump):
    """Оставить только вхождения, которые образуют связную цепочку
    (соседние строки одной многострочной сущности идут подряд).

    per_hits — списки пар (rect_display, rect_raw) по фрагментам сущности.
    Связность меряем по display-координатам (середины строк): на повёрнутых
    страницах сырое «вертикальное» соседство не работает, и блок организации
    (название + надпись логотипа) на титуле считался «сшитым» и целиком
    отбрасывался. Все допустимые цепочки объединяются, чтобы не потерять
    повторные вхождения; вхождения вне всякой цепочки отбрасываются — так
    кандидаты, склеенные из несвязанных строк («Ахметов» + «Ведомость» из
    таблицы), по-прежнему не вычерчиваются.
    """
    per_hits = [list(h) for h in per_hits if h]
    if not per_hits:
        return []
    if len(per_hits) == 1:
        return [raw for _, raw in per_hits[0]]
    out, seen = [], set()

    def rec(i, chosen):
        if i == len(per_hits):
            for _, raw in chosen:
                key = (round(raw.x0, 1), round(raw.y0, 1), round(raw.x1, 1), round(raw.y1, 1))
                if key not in seen:
                    seen.add(key)
                    out.append(raw)
            return
        for disp, raw in per_hits[i]:
            if chosen:
                p = chosen[-1][0]
                if abs((disp.y0 + disp.y1) * 0.5 - (p.y0 + p.y1) * 0.5) > max_jump:
                    continue
            rec(i + 1, chosen + [(disp, raw)])

    rec(0, [])
    return out


def _entity_rects(page, seg, tp):
    """Найти прямоугольники для сущности (её исходный фрагмент из текста страницы).

    Цепочка: всё вхождение целиком → построчные фрагменты → по словам
    (≥4 символов). search_for не всегда стыкует слова через перенос строки
    («Нижнем \nНовгороде»), поэтому нужен пословный запасной вариант —
    иначе часть сущности остаётся открытой.
    """
    def norm(s):
        return re.sub(r"\s+", " ", s).strip()

    rects = []
    whole = norm(seg)
    has_newlines = bool(re.search(r"\n", seg))
    if whole and not has_newlines:
        # однострочная сущность: все вхождения валидны (повторы одного и
        # того же текста на странице — тоже персональные данные)
        rects += page.search_for(whole, textpage=tp)
    # многострочные: только пословные фрагменты со связными цепочками
    if rects:
        return rects
    parts = []
    for part in re.split(r"\n+", seg):
        part = norm(part)
        if len(part) >= 2:
            parts.append(part)
    if len(parts) > 1:
        rm = page.rotation_matrix
        per = [[(_rot_rect(r, rm), r) for r in page.search_for(p, textpage=tp)]
               for p in parts]
        max_jump = 4.0 * _slot_h([[d for d, _ in hits] for hits in per])
        chain = _coherent_hits(per, max_jump)
        # ни одна строка сущности не привязывается к связному блоку →
        # кандидат «сшит» произвольно («Ахметов» + «Ведомость» из таблицы) —
        # вычерчивать нечего; чистые однострочные сущности ловятся отдельно
        return chain
    if len(parts) == 1:
        rects += page.search_for(parts[0], textpage=tp)
        return rects
    words = [w for w in whole.split() if len(w) >= 4]
    if words:
        rm = page.rotation_matrix
        per = [[(_rot_rect(r, rm), r) for r in page.search_for(w, textpage=tp)]
               for w in words]
        rects = _coherent_hits(per, 4.0 * _slot_h([[d for d, _ in hits] for hits in per]))
        return rects
    return rects


def _line_bands(page):
    """Слоты текстовых строк страницы: (x0, y0, x1, y1) в display-координатах.

    search_for возвращает прямоугольники высотой в слот шрифта (у этого PDF
    ~16.6 при интерлиньяже 13.7): верх/низ каждого прямоугольника залезают на
    соседние строки, и apply_redactions вырезает чужие глифы (белые дырки
    в соседних словах). Поэтому прямоугольники сущностей сужаем до
    «чернильной» полосы своей строки.
    """
    try:
        d = page.get_text("dict")
    except Exception:
        return []
    lines = []
    for block in d.get("blocks", []):
        for line in block.get("lines", []):
            bb = line.get("bbox")
            if not bb:
                continue
            text = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
            if not text:
                continue
            lines.append((bb[0], bb[1], bb[2], bb[3]))
    return lines


def _shrink_to_line_bands(rect, lines):
    """Разбить rect на полосы по строкам и сузить по «оси глифа».

    Многострочное вхождение (выделение на 2+ строки) даёт по полосе на строку.
    Сужение — только по короткой оси полосы (верх/низ обычной строки,
    лево/право повёрнутой): сужение по оси Y на повёрнутых страницах
    подрезало КОНЦЫ строк, и крайние глифы (кавычки в названии организации)
    не вырезались — оставалась одинокая «»» в файле.
    Если строк не нашлось — возвращаем rect без изменений.
    """
    import pymupdf as fitz
    out = []
    rect_h = rect.y1 - rect.y0
    for (lx0, ly0, lx1, ly1) in lines:
        if lx1 <= rect.x0 or lx0 >= rect.x1:
            continue
        y0, y1 = max(rect.y0, ly0), min(rect.y1, ly1)
        overlap = y1 - y0
        if overlap <= 0:
            continue
        slot = max(ly1 - ly0, 1.0)
        # строка считается «своей» только при существенном вертикальном
        # перекрытии: иначе полоса на строке соседей вырезала бы их глифы
        if overlap < 0.4 * rect_h and overlap < 0.6 * slot:
            continue
        # гигантская «строка» — это повёрнутый текст (водяной знак
        # «ДЛЯ СОГЛАСОВАНИЯ»): полоса на всю высоту листа уничтожает страницу
        if slot > 2.2 * rect_h:
            continue
        if (lx1 - lx0) < (ly1 - ly0):
            # повёрнутая строка: ось глифа — X, ось текста — Y. Сужаем по X,
            # концы строки (Y) не подрезаем — крайние глифы должны вырезаться
            inset = min(max(0.16 * (lx1 - lx0), 2.0), 6.0, 0.2 * (rect.x1 - rect.x0))
            nx0, nx1 = max(rect.x0, lx0 + inset), min(rect.x1, lx1 - inset)
            ny0, ny1 = max(rect.y0, ly0), min(rect.y1, ly1)
            if nx1 - nx0 < 2.0:
                pad = (lx1 - lx0) * 0.25
                nx0, nx1 = max(rect.x0, lx0 + pad), min(rect.x1, lx1 - pad)
        else:
            inset = min(max(0.16 * slot, 2.0), 6.0)
            nx0, nx1 = max(rect.x0, lx0), min(rect.x1, lx1)
            ny0, ny1 = ly0 + inset, ly1 - inset
            if ny1 - ny0 < 2.0:
                pad = (ly1 - ly0) * 0.25
                ny0, ny1 = ly0 + pad, ly1 - pad
        if nx1 - nx0 >= 1.0 and ny1 - ny0 >= 1.0:
            out.append(fitz.Rect(nx0, ny0, nx1, ny1))
    if not out:
        return [rect]
    return out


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
    """Зоны подписи на странице (pymupdf, raw-координаты): кластеры якорей.

    Слова get_text("words") приходят в «сырых» координатах страницы, а
    эвристики anchor_zones (угол логотипа издателя, «нижняя треть листа»
    для должностей утверждающего блока) задуманы в координатах ОТОБРАЖЕНИЯ.
    На повёрнутых страницах (титулы, утверждающие блоки) смешение систем
    давало ложные зоны и пропускало эмблему/подписи — поэтому слова
    переводятся в display-координаты, зоны считаются там и возвращаются
    обратно в сырые координаты (для get_drawings и redact-аннотаций).

    Вызывать ДО apply_redactions, иначе слово «Подпись» уже удалено.
    """
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    try:
        words = page.get_text("words") or []
    except Exception:
        return []
    if not words:
        return []
    try:
        rm = page.rotation_matrix
        drm = page.derotation_matrix
        word_disp = []
        for w in words:
            r = _rot_rect(fitz.Rect(w[:4]), rm)
            word_disp.append((r.x0, r.y0, r.x1, r.y1, w[4]))
        zones_disp = anchor_zones(word_disp, pad=pad,
                                  page_w=page.rect.width, page_h=page.rect.height)
        zones = []
        for (x, y, w_, h_) in zones_disp:
            rr = _rot_rect(fitz.Rect(x, y, x + w_, y + h_), drm)
            zones.append((rr.x0, rr.y0, rr.width, rr.height))
        return zones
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
    только в зоне блока подписи; zones=[] — векторную графику не трогаем
    вообще: на детальных листах (в т.ч. формата A4) синяя CAD-графика
    (дуги, отводы, штриховка) не является подписью.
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
            # Штамп ищем на ЛЮБОЙ странице: даже на A4-чертеже синяя
            # чертёжная графика не является подписью и трогать её нельзя.
            # Если штамп найден — чернила вырезаем только в нём; если нет и
            # страница насыщена векторной графикой (детальный лист без
            # распознанного штампа) — не трогаем вовсе; иначе (титул,
            # утверждающий блок, спецификация-таблица) — глобально.
            _zones = _signature_zones_fitz(page)
            if _zones:
                zones = _zones
            else:
                try:
                    _heavy = len(page.get_drawings()) >= 250
                except Exception:
                    _heavy = False
                zones = [] if _heavy else None
            # один TextPage на страницу (иначе каждая get_text/search_for
            # пересобирает страницу текста заново — основная невидимая работа)
            tp = page.get_textpage()
            text = page.get_text("text", textpage=tp)
            entities = self.engine.detect(text, enabled_types)
            # слоты строк — для сужения прямоугольников сущностей
            line_bands = _line_bands(page)
            page_pending = 0
            for ent in entities:
                seg = text[ent.start:ent.end] if 0 <= ent.start < ent.end <= len(text) else ent.text
                rects = _entity_rects(page, seg, tp)
                n_before = 0
                for r in rects:
                    for r2 in _shrink_to_line_bands(r, line_bands):
                        page.add_redact_annot(r2, fill=(1, 1, 1))
                        n_before += 1
                page_pending += n_before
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
        # Патч 1.1.1: очистка скрытых данных PDF (Author/Creator, XMP,
        # вложения, закладки, комментарии) — иначе ФИО остаются в служебных полях.
        from .metadata import scrub_fitz_document
        scrub_fitz_document(doc)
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
                    z = []
                    info2 = page_info.get(pno2)
                    if info2:
                        try:
                            z = anchor_zones(word_rects_from_items(info2[0]), page_w=pw, page_h=ph)
                        except Exception:
                            z = []
                    if z:
                        # штамп найден — чернила только в нём (даже на A4)
                        keep = [r for r in ink_rects if strict_intersects_any_zone(r, z)]
                    elif _is_sheet_page(pw, ph) or len(ink_rects) >= 40:
                        # насыщенный чертёж без распознанного штампа —
                        # не трогаем векторную графику вообще
                        keep = []
                    else:
                        # титул/утверждающий блок — глобальное правило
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
                draw_zones = None if graphics_on else []
                if graphics_on:
                    try:
                        z_disp = anchor_zones(word_rects_from_items(items), page_w=w, page_h=h)
                    except Exception:
                        z_disp = []
                    if z_disp:
                        draw_zones = []
                        for z in z_disp:
                            try:
                                zx, zy, zw, zh = rect_display_to_raw(z, raw_w, raw_h, rotation)
                                draw_zones.append((zx + ox, zy + oy, zw, zh))
                            except Exception:
                                continue
                    elif not _is_sheet_page(w, h) and len(page_ink.get(pno, [])) < 40:
                        draw_zones = None  # титул/утверждение — глобально
                    else:
                        draw_zones = []  # насыщенный чертёж без штампа — не трогать
                raw_rects = []
                for (x, y, rw, rh) in rects:
                    rx, ry, rrw, rrh = rect_display_to_raw((x, y, rw, rh), raw_w, raw_h, rotation)
                    raw_rects.append((rx + ox, ry + oy, rrw, rrh))
                # сначала выбрасываем сам текст из потоков содержимого,
                # потом закрываем остаток белым оверлеем
                try:
                    from .pdf_scrub import scrub_text_outside_rects
                    # на мелких/нестандартно-закодированных шрифтах (ЭП-штампы)
                    # «узкая» полоса промахивается мимо базовой линии — удаляем
                    # текст с запасом 3 pt; белую подложку держим как есть
                    scrub_rects = [(x, y - 3.0, rw, rh + 6.0) for (x, y, rw, rh) in raw_rects]
                    scrub_text_outside_rects(reader, writer.pages[pno], scrub_rects,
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
        # Патч 1.1.1: очистка метаданных и в fallback-бэкенде (pypdf).
        from .metadata import scrub_pypdf_writer
        scrub_pypdf_writer(writer)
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
