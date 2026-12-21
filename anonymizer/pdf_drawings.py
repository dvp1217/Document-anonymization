# -*- coding: utf-8 -*-
"""Векторная графика «чернилами» (подписи, цветные эмблемы) из content stream PDF.

Чистый Python (pypdf) — используется на Android, где нет PyMuPDF.
Эвристика: отслеживаем текущий цвет обводки/заливки по операторам RG/rg/K/k
(+ приближённый перевод CMYK→RGB), собираем координаты сегментов пути
m/l/c/v/y/re, закрашенных «чернилами» (синие/фиолетовые), и возвращаем
ограничивающие прямоугольники в координатах PDF (y снизу вверх) —
совместимо с pdf_overlay.build_overlay_pdf.

Кривые Безье всегда лежат внутри многоугольника своих контрольных точек,
поэтому bbox по всем точкам сегментов — надёжное (слегка свободное) покрытие.
"""


def _to_rgb(nums, is_cmyk=False):
    try:
        vals = [float(n) for n in nums]
    except Exception:
        return None
    if not vals:
        return None
    if is_cmyk:
        if len(vals) < 4:
            return None
        c, m, y, k = vals[:4]
        if max(vals) > 1.0:
            c, m, y, k = c / 100.0, m / 100.0, y / 100.0, k / 100.0
        return ((1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k))
    if len(vals) == 1:
        v = vals[0] / 255.0 if vals[0] > 1.0 else vals[0]
        return (v, v, v)
    if len(vals) >= 3:
        r, g, b = vals[:3]
        if max(r, g, b) > 1.0:
            r, g, b = r / 255.0, g / 255.0, b / 255.0
        return (r, g, b)
    return None


def _is_ink(rgb):
    if rgb is None:
        return False
    r, g, b = rgb
    return (b - max(r, g)) >= 0.10 and b >= 0.25 and r <= 0.75


# Порог «чёрнил» подписи: компактный штрих (не длиннее INK_MAX_DIM по
# стороне и не больше INK_MAX_AREA). Синие линии трасс, размерные линии
# и выноски на чертежах крупнее — их удалять нельзя: это содержимое
# документа, а не подпись. Общие константы для всех бэкендов.
INK_MAX_DIM = 250.0
INK_MAX_AREA = 15000.0


def is_compact_ink(w, h):
    """Подходит ли прямоугольник под «подпись чернилами» по размеру."""
    return max(w, h) <= INK_MAX_DIM and (w * h) <= INK_MAX_AREA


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


def _bounds_of_segments(segments):
    """Точный bbox ломаной из сегментов (m/l/c/v/y)."""
    xs, ys = [], []
    cur = None
    for kind, pts in segments:
        if kind == "m":
            cur = pts[0]
            xs.append(cur[0]); ys.append(cur[1])
            continue
        if kind == "l":
            tgt = pts[-1]
            if cur is not None:
                xs += [cur[0], tgt[0]]; ys += [cur[1], tgt[1]]
            cur = tgt
            continue
        if kind in ("c", "v", "y"):
            if cur is None:
                continue
            if kind == "c":
                c1, c2, end = pts
            elif kind == "v":
                c1, c2, end = cur, pts[0], pts[1]
            else:  # y: третья контрольная точка совпадает с конечной
                c1, c2, end = pts[0], pts[1], pts[1]
            pts_all = [cur, end] + [_cubic_point(cur, c1, c2, end, t)
                                    for t in _cubic_extrema(cur, c1, c2, end)]
            xs += [p[0] for p in pts_all]
            ys += [p[1] for p in pts_all]
            cur = end
            continue
    if not xs:
        return None
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def extract_ink_rects(input_path):
    """Генератор: (page_index, [(x, y, w, h), ...]) — чернильная векторная графика.

    Полноценный обход потока содержимого с учётом q/Q и cm: координаты
    приводятся из сырого пользовательского пространства к отображаемому
    кадру страницы (y-up). При любой ошибке — пустые списки.
    """
    try:
        from pypdf import PdfReader
        from pypdf.generic import ContentStream
    except Exception:
        return
    try:
        reader = PdfReader(input_path)
    except Exception:
        return

    from .pdf_text import point_raw_to_display
    from .pdf_scrub import _mul
    from .graphics_guard import fits_page

    for pno, page in enumerate(reader.pages):
        rects = []
        try:
            rotation = int(page.get("/Rotate", 0) or 0) % 360
            mb = page.mediabox
            raw_w, raw_h = float(mb.right) - float(mb.left), float(mb.top) - float(mb.bottom)
            disp_w, disp_h = (raw_h, raw_w) if rotation in (90, 270) else (raw_w, raw_h)
            mb_ox, mb_oy = float(mb.left), float(mb.bottom)
            contents = page.get_contents()
            if contents is None:
                yield pno, rects
                continue
            cs = ContentStream(contents, reader)
        except Exception:
            yield pno, rects
            continue

        ictm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        stack = []
        cur_color = None
        segments = []

        def _pt(x, y):
            return (ictm[0] * x + ictm[2] * y + ictm[4],
                    ictm[1] * x + ictm[3] * y + ictm[5])

        for operands, operator in cs.operations:
            op = operator.decode("utf-8", "ignore") if isinstance(operator, bytes) else str(operator)
            # Цвет задаётся ПЕРЕД операцией рисования — после построения пути.
            if op in ("RG", "rg"):
                cur_color = _to_rgb(operands, is_cmyk=False)
                continue
            if op in ("K", "k"):
                cur_color = _to_rgb(operands, is_cmyk=True)
                continue
            if op in ("G", "g"):
                cur_color = _to_rgb(operands, is_cmyk=False)
                continue
            if op in ("SC", "sc"):
                try:
                    cur_color = _to_rgb(operands, is_cmyk=len(operands) == 4)
                except Exception:
                    cur_color = None
                continue
            if op in ("CS", "cs"):
                cur_color = None
                continue
            if op == "q":
                stack.append(ictm)
                continue
            if op == "cm":
                try:
                    m = tuple(float(o) for o in operands[:6])
                    ictm = _mul(ictm, m)
                except Exception:
                    pass
                continue
            if op == "Q":
                if stack:
                    ictm = stack.pop()
                    cur_color = None
                continue
            if op == "m":
                try:
                    flat = [float(o) for o in operands]
                    pt = _pt(flat[0], flat[1])
                    segments.append(("m", [pt]))
                except Exception:
                    pass
                continue
            if op == "l":
                try:
                    flat = [float(o) for o in operands]
                    segments.append(("l", [_pt(flat[0], flat[1])]))
                except Exception:
                    pass
                continue
            if op in ("c", "v", "y"):
                try:
                    flat = [float(o) for o in operands]
                except Exception:
                    continue
                if op == "c":
                    pts = [_pt(flat[i], flat[i + 1]) for i in range(0, 6, 2)]
                    segments.append(("c", pts))
                elif op == "v":
                    pts = [_pt(flat[0], flat[1]), _pt(flat[2], flat[3])]
                    segments.append(("v", pts))
                else:  # y
                    pts = [_pt(flat[0], flat[1]), _pt(flat[2], flat[3])]
                    segments.append(("y", pts))
                # точные экстремумы по кривой считаем по контрольным точкам сегмента:
                # для bbox достаточно сечения — используем _bounds_of_segments логику ниже
                continue
            if op == "re":
                try:
                    x, y, w, h = (float(o) for o in operands[:4])
                except Exception:
                    continue
                if _is_ink(cur_color):
                    corners = [_pt(x, y), _pt(x + w, y), _pt(x + w, y + h), _pt(x, y + h)]
                    xs = [p[0] for p in corners]; ys = [p[1] for p in corners]
                    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
                    if (x1 - x0) >= 1.5 and (y1 - y0) >= 1.5 and is_compact_ink(x1 - x0, y1 - y0):
                        corners2 = [point_raw_to_display((px + mb_ox, py + mb_oy), raw_w, raw_h, rotation)
                                    for px, py in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
                        xs2 = [p[0] for p in corners2]; ys2 = [p[1] for p in corners2]
                        dx0, dy0 = min(xs2), min(ys2)
                        rect = (dx0, dy0, max(xs2) - dx0, max(ys2) - dy0)
                        if fits_page(rect, disp_w, disp_h):
                            rects.append(rect)
                continue
            if op in ("S", "s", "f", "F", "f*", "b", "B", "b*", "B*"):
                if _is_ink(cur_color):
                    bounds = _bounds_of_segments(segments)
                    if bounds is not None:
                        x0, y0, w_b, h_b = bounds
                        x1, y1 = x0 + w_b, y0 + h_b
                        # только компактный штрих (подпись): крупные синие
                        # линии трасс/размерные линии не трогаем
                        if w_b >= 1.5 and h_b >= 1.5 and is_compact_ink(w_b, h_b):
                            corners2 = [point_raw_to_display((px + mb_ox, py + mb_oy), raw_w, raw_h, rotation)
                                        for px, py in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
                            xs2 = [p[0] for p in corners2]; ys2 = [p[1] for p in corners2]
                            dx0, dy0 = min(xs2), min(ys2)
                            rect = (dx0, dy0, max(xs2) - dx0, max(ys2) - dy0)
                            if fits_page(rect, disp_w, disp_h):
                                rects.append(rect)
                segments = []
                continue
            if op == "n":
                segments = []
                continue
            if op in ("BT", "ET", "Do", "W", "gs", "BDC", "EMC", "CS", "cs"):
                # текст/вложенные объекты не разрывают текущий путь, но
                # подстраховываемся от утечки состояния
                if op == "W":
                    pass
                continue
        yield pno, rects
