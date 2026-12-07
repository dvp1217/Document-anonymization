# -*- coding: utf-8 -*-
"""Извлечение текста и точных прямоугольников символов через pdfminer.six.

Чистый Python — работает на Android. Используется во fallback-режиме
(merge белых прямоугольников поверх страниц через pypdf).
"""


def extract_page_chars(page_layout):
    """По лэйауту страницы возвращает список элементов:

    [{"t": str, "bbox": (x0,y0,x1,y1) | None, "line": int}, ...]
    и итоговую строку text, индексы которой совпадают с элементами.
    """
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


def extract_pages_info(input_path):
    """Генератор: (page_index, items, text, width, height) для каждой страницы."""
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LAParams

    for pno, layout in enumerate(extract_pages(input_path, laparams=LAParams())):
        items, text = extract_page_chars(layout)
        yield pno, items, text, layout.width, layout.height
