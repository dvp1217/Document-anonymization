# -*- coding: utf-8 -*-
"""Общий предохранитель от «вырезания чертежа целиком» при графической очистке.

Эвристика «синие чернила = подпись/эмблема» на строительных чертежах и схемах
даёт ложные срабатывания: основной контур трубопровода/схема — это тоже
«синие чернила», часто единым векторным контуром через весь лист.
Подпись или эмблема физически не может занимать бо́льшую часть листа, поэтому
графические элементы, крупнее MAX_GRAPHICS_PAGE_FRACTION площади страницы,
считаются основным содержимым документа и НЕ закрашиваются.
"""

MAX_GRAPHICS_PAGE_FRACTION = 0.08


def page_area(page_w, page_h):
    try:
        w, h = float(page_w), float(page_h)
    except Exception:
        return 1.0
    return max(w, 1.0) * max(h, 1.0)


def fits_page(rect, page_w, page_h, frac=MAX_GRAPHICS_PAGE_FRACTION):
    """True, если rect достаточно мал, чтобы быть подписью/эмблемой.

    rect — (x, y, w, h). Учитывается только площадь относительно листа.
    """
    try:
        _, _, w, h = rect
        return (float(w) * float(h)) <= frac * page_area(page_w, page_h)
    except Exception:
        return False


import re

# «Якоря» блока подписи: строки углового штампа/графы утверждения
# (Разраб., Проверил, Н.контр., ГИП, Утверждаю, Согласовано, Подп. и дата,
# Инв. № подл., Взам. инв. №). Внешний регистр/пробелы не критичны.
_ANCHOR_STEMS = ("разраб", "провер", "контр", "гип", "утвержд", "согласован",
                 "подп", "взам", "инв")


def _is_anchor_word(word) -> bool:
    """Слово-якорь графы штампа/утверждения («Разраб.», «Н.контр.», «Подп»…).

    Совпадение ищем по «ядру» слова (буквы без точек/пробелов) с ограничением
    длины: подстрочное сравнение давало ложные якоря — «**Подп**раздел» и
    «**инв**.номер» попадали под «подп»/«инв», создавали фиктивные зоны
    штампа и тем самым запрещали глобальную зачистку чернил (эмблема
    организации на титульном листе оставалась в файле).
    """
    core = re.sub(r"[^A-Za-zА-Яа-яЁё]", "", str(word)).lower()
    if not core:
        return False
    for stem in _ANCHOR_STEMS:
        if core.find(stem) >= 0 and len(core) <= len(stem) + 4:
            return True
    return False


def _intersects(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (ax + aw < bx or bx + bw < ax or ay + ah < by or by + bh < ay)


def _merge(rects):
    """Слить пересекающиеся прямоугольники (кластеры якорей)."""
    boxes = [list(r) for r in rects]
    merged = True
    while merged:
        merged = False
        out = []
        used = [False] * len(boxes)
        for i in range(len(boxes)):
            if used[i]:
                continue
            cur = boxes[i]
            for j in range(i + 1, len(boxes)):
                if used[j]:
                    continue
                if _intersects(tuple(cur), tuple(boxes[j])):
                    x0 = min(cur[0], boxes[j][0]); y0 = min(cur[1], boxes[j][1])
                    x1 = max(cur[0] + cur[2], boxes[j][0] + boxes[j][2])
                    y1 = max(cur[1] + cur[3], boxes[j][1] + boxes[j][3])
                    cur = [x0, y0, x1 - x0, y1 - y0]
                    used[j] = True
                    merged = True
            used[i] = True
            out.append(cur)
        boxes = out
    return [tuple(b) for b in boxes]


# Должностные слова блоков утверждения (директор/инженер/руководител…).
# Курсивная подпись стоит справа от должности и может не пересекаться
# с узким якорем штампа — для этих слов расширяем прямоугольник сильнее,
# но только в нижней трети листа (примечания «инженерные сети» посередине
# чертежа — не подпись, и CAD-графику там трогать нельзя).
_TITLE_ANCHOR_RE = re.compile(r"(директор|инженер|руководител|уполномоченн)", re.IGNORECASE)
_TITLE_PAD = 130.0


def anchor_zones(word_rects, pad=60.0, page_w=None, page_h=None):
    """word_rects — список (x0, y0, x1, y1, word) в ОДНОЙ системе координат.

    Возвращает список зон подписи (кластеры якорей + паддинг). Пусто — якорей нет.
    """
    hits = []
    for x0, y0, x1, y1, word in word_rects:
        try:
            w = float(x1) - float(x0)
            h = float(y1) - float(y0)
            # водяные знаки/повёрнутые надписи схлопываются в «слово» на пол-страницы;
            # якоря — всегда мелкие слова (строки штампа)
            if w > 150.0 or h > 150.0:
                continue
            if _is_anchor_word(word):
                hits.append((x0 - pad, y0 - pad, w + 2 * pad, h + 2 * pad))
            elif page_h is not None and _TITLE_ANCHOR_RE.search(str(word)) and y0 > 0.62 * float(page_h):
                hits.append((x0 - _TITLE_PAD, y0 - pad, w + 2 * _TITLE_PAD, h + 2 * pad))
        except Exception:
            continue
    if not hits:
        return []
    zones = _merge(hits)
    # верхний левый угол листа: логотип издателя (у ГОСТ-штампа он всегда
    # снизу справа — шапки листов не содержат чертёжной графики)
    if page_w and page_h:
        zones = _merge(zones + [(0.0, 0.0, 0.5 * float(page_w), 0.18 * float(page_h))])
    return zones


def intersects_any_zone(rect, zones):
    if not zones:
        return True  # якорей нет — не сужаем (офисные документы без штампа)
    return any(_intersects(rect, z) for z in zones)


def word_rects_from_items(items):
    """items ({t, bbox, line}) из pdf_text -> список (x0, y0, x1, y1, word)."""
    words = []
    cur = []

    def flush():
        nonlocal cur
        if cur:
            xs0 = min(b[0] for _, b in cur); ys0 = min(b[1] for _, b in cur)
            xs1 = max(b[2] for _, b in cur); ys1 = max(b[3] for _, b in cur)
            words.append((xs0, ys0, xs1, ys1, "".join(t for t, _ in cur)))
            cur = []

    for it in items:
        try:
            t = it.get("t", "")
            b = it.get("bbox")
        except Exception:
            continue
        if not t or t.strip() == "" or b is None:
            flush()
            continue
        cur.append((t, b))
    flush()
    return words


def strict_intersects_any_zone(rect, zones):
    """Строгое сужение до зон штампа: пустые зоны — ничего не сохраняем.

    В отличие от intersects_any_zone (где пустые зоны = не сужаем),
    используется для графики «чернильных» подписей: вырезание векторных
    контуров разрешено ТОЛЬКО внутри штампа. Вне штампа CAD-графика —
    не подпись, и её трогать нельзя даже если зоны не найдены.
    """
    if not zones:
        return False
    return any(_intersects(rect, z) for z in zones)
