# -*- coding: utf-8 -*-
"""Извлечение текста и прямоугольников символов из PDF.

Два пути:
  1. pypdfium2 (ctypes к PDFium) — быстро, точные bbox символов. Работает
     там, где нативная libpdfium совместима с платформой (Linux/Windows/macOS
     с самим pypdfium2). На Android в APK попадает колёсо для хост-платформы
     (manylinux x86_64), поэтому на ARM устройствах libpdfium не грузится —
     здесь любой сбой выбран как сигнал отказа и используется запасной путь.
  2. pdfminer.six — чистый Python, работает на Android всегда.

extract_pages_info — диспетчер: pdfium, при любой ошибке — pdfminer.
Структура items: [{"t": str, "bbox": (x0,y0,x1,y1) | None, "line": int}],
text == ''.join(it['t']) — индексы текста совпадают с элементами.
"""

__all__ = ["extract_pages_info", "rects_for_span", "extract_pages_images_info"]


# ---------- pypdfium2 ----------

def raw_dims(w_disp, h_disp, rotation):
    """Сырые (mediabox) размеры по отображаемым и повороту."""
    rot = int(rotation or 0) % 360
    if rot in (90, 270):
        return h_disp, w_disp
    return w_disp, h_disp


def rect_raw_to_display(rect, raw_w, raw_h, rotation):
    """Сырой mediabox (y-up) -> отображаемый кадр (y-up), y от нижнего края."""
    x, y, w, h = rect
    rot = int(rotation or 0) % 360
    if rot == 0:
        return (x, y, w, h)
    if rot == 90:
        return (y, raw_w - (x + w), h, w)
    if rot == 180:
        return (raw_w - (x + w), raw_h - (y + h), w, h)
    if rot == 270:
        return (raw_h - (y + h), x, h, w)
    return (x, y, w, h)


def point_raw_to_display(pt, raw_w, raw_h, rotation):
    """Точка сырого mediabox -> отображаемый кадр (y-up)."""
    x, y = pt
    rot = int(rotation or 0) % 360
    if rot == 0:
        return (x, y)
    if rot == 90:
        return (y, raw_w - x)
    if rot == 180:
        return (raw_w - x, raw_h - y)
    if rot == 270:
        return (raw_h - y, x)
    return (x, y)


def rect_raw_to_display_points(rect, raw_w, raw_h, rotation):
    """Прямоугольник сырого кадра -> отображаемый кадр (через 4 угла)."""
    x, y, w, h = rect
    corners = [point_raw_to_display(p, raw_w, raw_h, rotation)
               for p in ((x, y), (x + w, y), (x + w, y + h), (x, y + h))]
    xs = [p[0] for p in corners]
    ys = [p[1] for p in corners]
    return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


def corners_raw_to_display(bbox, raw_w, raw_h, rotation):
    """То же, но bbox в угловом формате (x0, y0, x1, y1) — как у items."""
    x0, y0, x1, y1 = bbox
    x, y, w, h = rect_raw_to_display((x0, y0, x1 - x0, y1 - y0), raw_w, raw_h, rotation)
    return (x, y, x + w, y + h)


def rect_display_to_raw(rect, raw_w, raw_h, rotation):
    """Отображаемый кадр (y-up) -> сырой mediabox (y-up), для оверлея pypdf."""
    x, y, w, h = rect
    rot = int(rotation or 0) % 360
    if rot == 0:
        return (x, y, w, h)
    if rot == 90:
        return (raw_w - (y + h), x, h, w)
    if rot == 180:
        return (raw_w - (x + w), raw_h - (y + h), w, h)
    if rot == 270:
        return (y, raw_h - (x + w), h, w)
    return (x, y, w, h)


def _extract_pages_info_pdfium(input_path):
    import pypdfium2 as pdfium
    from pypdfium2 import raw as pdfium_c

    doc = pdfium.PdfDocument(input_path)
    try:
        for pno in range(len(doc)):
            page = doc[pno]
            try:
                w_d, h_d = page.get_width(), page.get_height()
                rotation = page.get_rotation()
                raw_w, raw_h = raw_dims(w_d, h_d, rotation)
                tp = page.get_textpage()
                try:
                    items, text = _chars_pdfium(tp, pdfium_c)
                finally:
                    tp.close()
                for it in items:
                    if it["bbox"] is not None:
                        it["bbox"] = corners_raw_to_display(it["bbox"], raw_w, raw_h, rotation)
                yield pno, items, text, w_d, h_d
            finally:
                page.close()
    finally:
        doc.close()


def _chars_pdfium(tp, pdfium_c):
    items = []
    chars = []
    line_id = 0
    n = tp.count_chars()
    for i in range(n):
        u = pdfium_c.FPDFText_GetUnicode(tp, i)
        ch = chr(u) if u else "�"
        if ch in ("\r", "\n", "\t", "\x0b", "\x0c"):
            items.append({"t": ch, "bbox": None, "line": line_id})
            chars.append(ch)
            if ch == "\n":
                line_id += 1
            continue
        try:
            l, b, r, t = tp.get_charbox(i)
            bbox = (min(l, r), min(b, t), max(l, r), max(b, t))
        except Exception:
            bbox = None
        items.append({"t": ch, "bbox": bbox, "line": line_id})
        chars.append(ch)
    return items, "".join(chars)


# ---------- pdfminer.six (чистый Python, Android) ----------

def extract_page_chars(page_layout):
    """По лэйауту страницы (pdfminer) возвращает items и text."""
    from pdfminer.layout import LTTextContainer, LTTextLine, LTChar, LTAnno

    items = []
    line_id = -1
    for element in page_layout:
        if not isinstance(element, LTTextContainer):
            continue
        for line in element:
            if not isinstance(line, LTTextLine):
                continue
            line_id += 1
            for obj in line:
                if isinstance(obj, LTChar):
                    items.append({"t": obj.get_text(), "bbox": obj.bbox, "line": line_id})
                elif isinstance(obj, LTAnno):
                    items.append({"t": obj.get_text(), "bbox": None, "line": line_id})
            items.append({"t": "\n", "bbox": None, "line": line_id})
    text = "".join(it["t"] for it in items)
    return items, text


def _extract_pages_info_pdfminer(input_path):
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LAParams

    for pno, layout in enumerate(extract_pages(input_path, laparams=LAParams())):
        items, text = extract_page_chars(layout)
        yield pno, items, text, layout.width, layout.height


def _walk_images(layout):
    """Рекурсивно собрать LTImage из лэйаута (включая вложенные фигуры)."""
    from pdfminer.layout import LTImage
    rects = []

    def walk(el):
        try:
            children = list(el)
        except Exception:
            return
        for child in children:
            if isinstance(child, LTImage):
                try:
                    x0, y0, x1, y1 = child.bbox
                    if (x1 - x0) >= 2 and (y1 - y0) >= 2:
                        rects.append((x0, y0, x1 - x0, y1 - y0))
                except Exception:
                    pass
            else:
                walk(child)

    walk(layout)
    return rects


def _extract_pages_images_info_pdfium(input_path):
    """Изображения через pypdfium2 (быстро, C). bbox в координатах PDF (y снизу вверх)."""
    import pypdfium2 as pdfium
    from pypdfium2 import raw as pdfium_c

    doc = pdfium.PdfDocument(input_path)
    try:
        for pno in range(len(doc)):
            page = doc[pno]
            try:
                w_d, h_d = page.get_width(), page.get_height()
                rotation = page.get_rotation()
                raw_w, raw_h = raw_dims(w_d, h_d, rotation)
                rects = []
                for obj in page.get_objects():
                    try:
                        if pdfium_c.FPDFPageObj_GetType(obj.raw) != pdfium_c.FPDF_PAGEOBJ_IMAGE:
                            continue
                        l, b, r, t = obj.get_bounds()
                        l, b, r, t = min(l, r), min(b, t), max(l, r), max(b, t)
                        if (r - l) >= 1.5 and (t - b) >= 1.5:
                            rects.append(rect_raw_to_display((l, b, r - l, t - b), raw_w, raw_h, rotation))
                    except Exception:
                        continue
                yield pno, rects
            finally:
                page.close()
    finally:
        doc.close()


def extract_pages_images_info(input_path):
    """Генератор: (page_index, [(x, y, w, h), ...]) bbox всех изображений страницы.

    Сначала pypdfium2 (быстро); при любой ошибке — pdfminer.six (Android без libpdfium).
    """
    try:
        gen = _extract_pages_images_info_pdfium(input_path)
        first = next(gen, None)
        if first is None:
            raise RuntimeError("пустой документ или ошибка pdfium")
    except Exception:
        try:
            from pdfminer.high_level import extract_pages
            from pdfminer.layout import LAParams
        except Exception:
            return
        for pno, layout in enumerate(extract_pages(input_path, laparams=LAParams())):
            try:
                yield pno, _walk_images(layout)
            except Exception:
                yield pno, []
        return

    yield first
    yield from gen


# ---------- публичный API ----------

def extract_pages_info(input_path):
    """Генератор: (page_index, items, text, width, height) для каждой страницы.

    Сначала pypdfium2; при любой ошибке (например, неродная libpdfium в APK) —
    pdfminer.six. bbox в PDF-единицах, y снизу вверх.
    """
    try:
        # материализуем первую страницу — именно на ней обычно падает загрузка .so
        gen = _extract_pages_info_pdfium(input_path)
        first = next(gen, None)
        if first is None:
            raise RuntimeError("пустой документ или ошибка pdfium")
    except Exception:
        yield from _extract_pages_info_pdfminer(input_path)
        return

    yield first
    yield from gen


def rects_for_span(items, start, end, pad=1.5):
    """Объединить bbox символов span в построчные прямоугольники.

    Группировка геометрическая (по близости y-центра), а не по номеру строки:
    во многих CAD-PDF на повёрнутых страницах PDFium выдаёт один «поток»
    символов для нескольких визуальных строк (текст рисуется вертикальными
    полосами), и группировка по line даёт гигантский прямоугольник через
    полстраницы.
    """
    boxes = []
    for i in range(max(0, start), min(end, len(items))):
        b = items[i]["bbox"]
        if b is not None:
            boxes.append(b)
    if not boxes:
        return []

    boxes.sort(key=lambda b: (b[1] + b[3]) / 2.0)
    clusters = []
    cur = [boxes[0]]
    cy = (boxes[0][1] + boxes[0][3]) / 2.0
    for b in boxes[1:]:
        byc = (b[1] + b[3]) / 2.0
        tol = max(4.0, 0.6 * (b[3] - b[1]))
        if abs(byc - cy) <= tol:
            cur.append(b)
            cy = sum((x[1] + x[3]) / 2.0 for x in cur) / len(cur)
        else:
            clusters.append(cur)
            cur = [b]
            cy = byc
    clusters.append(cur)

    rects = []
    for cl in clusters:
        x0 = min(b[0] for b in cl) - pad
        y0 = min(b[1] for b in cl)
        x1 = max(b[2] for b in cl) + pad
        y1 = max(b[3] for b in cl)
        h = y1 - y0
        # Белое закрашивание не удаляет текст, а рисует поверх него:
        # любой инсет оставляет видимыми края глифов. Берём объединение
        # полных bbox глифов строки без сужения — риск задеть соседнюю
        # строку минимален (union сам по себе плотный по краям чернил).
        rects.append((x0, y0, x1 - x0, max(1.0, h)))
    return rects
