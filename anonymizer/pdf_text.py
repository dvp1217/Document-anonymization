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

def _extract_pages_info_pdfium(input_path):
    import pypdfium2 as pdfium
    from pypdfium2 import raw as pdfium_c

    doc = pdfium.PdfDocument(input_path)
    try:
        for pno in range(len(doc)):
            page = doc[pno]
            try:
                w, h = page.get_width(), page.get_height()
                tp = page.get_textpage()
                try:
                    items, text = _chars_pdfium(tp, pdfium_c)
                finally:
                    tp.close()
                yield pno, items, text, w, h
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


def extract_pages_images_info(input_path):
    """Генератор: (page_index, [(x, y, w, h), ...]) bbox всех изображений страницы.

    Чистый Python (pdfminer.six) — для Android. Возвращает пустой список,
    если изображения не найдены или страница не парсится.
    """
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
    """Объединить bbox символов span в построчные прямоугольники."""
    by_line = {}
    for i in range(max(0, start), min(end, len(items))):
        it = items[i]
        if it["bbox"] is None:
            continue
        by_line.setdefault(it["line"], []).append(it["bbox"])
    rects = []
    for line, boxes in by_line.items():
        x0 = min(b[0] for b in boxes) - pad
        y0 = min(b[1] for b in boxes) - pad
        x1 = max(b[2] for b in boxes) + pad
        y1 = max(b[3] for b in boxes) + pad
        rects.append((x0, y0, x1 - x0, y1 - y0))
    return rects
