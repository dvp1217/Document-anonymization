# -*- coding: utf-8 -*-
"""Реальное удаление текста из PDF без внешних движков (fallback/Android).

Векторный белый оверлей только ЗАКРЫВАЕТ текст: глифы остаются в потоке
содержимого и извлекаются любым просмотрщиком/парсером. Этот модуль
выкидывает текстовые операции (Tj/TJ/'/"), чьи знаки попадают в зоны
редактирования, прямо из потоков содержимого (включая Form XObject).

Потоки модифицируются на месте (set_data), объекты не заменяются —
это сохраняет валидность ссылок в дереве объектов PDF.

Движок — минимальный трекер текстового состояния (BT/ET, Tm/Td/TD/T*,
Tc/Tw/Tz/TL, Tf, q/Q/cm, Do). Ширины глифов берутся из /W (Type0) или
/Widths (simple fonts); при отсутствии — /DW или 1000.
"""
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    ContentStream,
    DictionaryObject,
    TextStringObject,
)

from .pdf_drawings import is_compact_ink

__all__ = ["scrub_text_outside_rects"]

# Синий текст длиной не больше INK_TEXT_MAX_ADV (≈1–2 слова) считаем
# подписью-«чернилами» и выкидываем; длинный синий текст на чертежах —
# технические подписи («Т1, Т2 325х8-ППУ1-ПЭ») — сохраняем.
INK_TEXT_MAX_ADV = 60.0


# ---------- матрицы (столбец-вектор, PDF) ----------

def _mul(m1, m2):
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


# ---------- пересечение отрезка с прямоугольником ----------

def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_seg(a, b, p):
    return (min(a[0], b[0]) - 1e-6 <= p[0] <= max(a[0], b[0]) + 1e-6 and
            min(a[1], b[1]) - 1e-6 <= p[1] <= max(a[1], b[1]) + 1e-6)


def _seg_inter(p1, p2, p3, p4):
    d1, d2 = _orient(p3, p4, p1), _orient(p3, p4, p2)
    d3, d4 = _orient(p1, p2, p3), _orient(p1, p2, p4)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return True
    if abs(d1) < 1e-9 and _on_seg(p3, p4, p1):
        return True
    if abs(d2) < 1e-9 and _on_seg(p3, p4, p2):
        return True
    if abs(d3) < 1e-9 and _on_seg(p1, p2, p3):
        return True
    if abs(d4) < 1e-9 and _on_seg(p1, p2, p4):
        return True
    return False


def _decode_text(raw, mode, cmap):
    if mode == "cid2":
        units = [int.from_bytes(raw[i:i + 2], "big") for i in range(0, len(raw) - 1, 2)]
    else:
        units = list(raw)
    return "".join(cmap.get(u, "") for u in units)


def _seg_hits_rect(p0, p1, rect):
    x, y, w, h = rect
    rx0, ry0, rx1, ry1 = x, y, x + w, y + h
    if rx0 <= p0[0] <= rx1 and ry0 <= p0[1] <= ry1:
        return True
    if rx0 <= p1[0] <= rx1 and ry0 <= p1[1] <= ry1:
        return True
    corners = [(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)]
    edges = [(corners[i], corners[(i + 1) % 4]) for i in range(4)]
    return any(_seg_inter(p0, p1, e0, e1) for e0, e1 in edges)


# ---------- шрифты ----------

def _parse_w_array(w_obj):
    out = {}
    arr = list(w_obj)
    i, n = 0, len(arr)
    while i < n:
        try:
            first = int(arr[i])
        except Exception:
            break
        nxt = arr[i + 1] if i + 1 < n else None
        if isinstance(nxt, ArrayObject):
            for j, wj in enumerate(nxt):
                try:
                    out[first + j] = float(wj)
                except Exception:
                    pass
            i += 2
        else:
            try:
                last = int(nxt)
                wd = float(arr[i + 2])
            except Exception:
                break
            for cid in range(first, last + 1):
                out[cid] = wd
            i += 3
    return out


def _font_mode_and_widths(font_obj):
    """(mode, widths, dw): mode 'cid2' (Type0/Identity) или 'byte'."""
    try:
        subtype = str(font_obj.get("/Subtype", ""))
        if subtype == "/Type0":
            desc = font_obj.get("/DescendantFonts")
            d = desc[0].get_object() if desc else font_obj
            widths = {}
            try:
                dw = float(d.get("/DW", 1000))
            except Exception:
                dw = 1000.0
            w = d.get("/W")
            if w is not None:
                try:
                    widths = _parse_w_array(w.get_object())
                except Exception:
                    widths = {}
            return "cid2", widths, dw
        first = int(font_obj.get("/FirstChar", 0))
        ws = font_obj.get("/Widths")
        widths = {}
        if ws is not None:
            try:
                widths = {first + i: float(w) for i, w in enumerate(ws)}
            except Exception:
                widths = {}
        try:
            dw = float(font_obj.get("/MissingWidth", 1000))
        except Exception:
            dw = 1000.0
        return "byte", widths, dw
    except Exception:
        return "byte", {}, 1000.0


def _raw_bytes(operand):
    # pypdf хранит исходные байты на объекте (_original_bytes); повторная
    # перекодировка через latin-1 разрушает многобайтовые CID-строки
    orig = getattr(operand, "_original_bytes", None)
    if orig is not None:
        return bytes(orig)
    if isinstance(operand, ByteStringObject):
        return bytes(operand)
    if isinstance(operand, TextStringObject):
        try:
            return str(operand).encode("latin-1", "ignore")
        except Exception:
            return b""
    return b""


def _string_advance(raw, mode, widths, dw, size, tc, tw, tz):
    adv = 0.0
    scale = size * (tz / 100.0)
    if mode == "cid2":
        units = [int.from_bytes(raw[i:i + 2], "big") for i in range(0, len(raw) - 1, 2)]
    else:
        units = list(raw)
    for cid in units:
        adv += widths.get(cid, dw) / 1000.0 * scale
        adv += tc
        if cid == 32:
            adv += tw
    return adv


def _is_ink(rgb):
    if not rgb:
        return False
    try:
        r, g, b = rgb[:3]
    except Exception:
        return False
    return (b - max(r, g)) >= 0.10 and b >= 0.25 and r <= 0.75


def _to_rgb_simple(operands, is_cmyk):
    try:
        vals = [float(o) for o in operands]
    except Exception:
        return None
    if len(vals) == 1:
        v = vals[0] / 255.0 if vals[0] > 1.0 else vals[0]
        return (v, v, v)
    if len(vals) >= 3:
        r, g, b = vals[:3]
        if max(r, g, b) > 1.0:
            r, g, b = r / 255.0, g / 255.0, b / 255.0
        if is_cmyk:
            if len(vals) >= 4:
                c, m, y, k = vals[:4]
                if max(c, m, y, k) > 1.0:
                    c, m, y, k = c / 255.0, m / 255.0, y / 255.0, k / 255.0
                return (1 - min(1, c + k), 1 - min(1, m + k), 1 - min(1, y + k))
        return (r, g, b)
    return None


def _op_bytes(op):
    return op.decode("utf-8", "ignore") if isinstance(op, bytes) else str(op)


def _num(operands, k):
    try:
        return float(operands[k])
    except Exception:
        return None


def _first_num(operands):
    """Число из операнда, допускает массив из одного числа (Tz [69.92])."""
    if not operands:
        return None
    o = operands[0]
    try:
        return float(o)
    except Exception:
        try:
            return float(o[0])
        except Exception:
            return None


def _to_unicode_map(font_obj):
    """Обратное отображение CID -> Unicode из ToUnicode CMap шрифта."""
    try:
        tu = font_obj.get("/ToUnicode")
        if tu is None:
            return {}
        data = tu.get_object().get_data().decode("latin-1", "ignore")
    except Exception:
        return {}
    import re as _re
    m = {}
    for bm in _re.finditer(r"beginbfchar(.*?)endbfchar", data, _re.S):
        for c in _re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", bm.group(1)):
            try:
                m[int(c.group(1), 16)] = chr(int(c.group(2), 16))
            except Exception:
                pass
    for bm in _re.finditer(r"beginbfrange(.*?)endbfrange", data, _re.S):
        for c in _re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", bm.group(1)):
            try:
                a, b, base = int(c.group(1), 16), int(c.group(2), 16), int(c.group(3), 16)
                for k in range(a, min(b, a + 0xFFFF) + 1):
                    m[k] = chr(base + k - a)
            except Exception:
                pass
    return m


def _norm_text(s):
    """Нормализация для контентного сравнения: без пробелов, в нижнем регистре."""
    import re as _re
    return _re.sub(r"\s+", "", s or "").casefold()


class _FlowState:
    """Состояние графики и текста одного логического потока содержимого."""

    def __init__(self, ictm):
        self.ictm = ictm
        self.stack = []
        self.tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)  # матрица начала строки (Tlm)
        self.tm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)   # текущая текстовая матрица (Tm)
        self.tc = 0.0
        self.tw = 0.0
        self.tz = 100.0
        self.tl = 0.0
        self.font_mode = ("byte", {}, 1000.0)
        self.cmap = {}
        self.size = 0.0
        self.fill_color = None
        self.stroke_color = None
        self.tr_mode = 0


class _Scrubber:
    def __init__(self, reader, raw_rects, entity_texts=(), raw_zones=None):
        self.reader = reader
        self.raw_rects = raw_rects
        self.blanked = 0
        # зоны штампа в RAW-координатах (y-up): на чертёжных листах «чернила»
        # выкрашиваем только внутри них. None — нет ограничения (A4: глобально),
        # [] — штампа не найдено: «чернила» вообще не выкрашиваем.
        self.raw_zones = raw_zones
        # контентный ключ: нормализованные строки сущностей — не зависят
        # от корректности CTM/ширин шрифтов (у CAD-экспортов эти вычисления
        # расходятся с рендерером, и позиционная проверка промахивается)
        self.entity_texts = [_norm_text(t) for t in entity_texts if _norm_text(t)]
        self.entity_texts = [t for t in self.entity_texts if len(t) >= 2]
        self._stream_cmaps = {}

    def _cmaps_of(self, resources):
        cmaps = {}
        try:
            fdict = resources.get("/Font") if resources is not None else None
            if fdict is not None:
                for name, ref in fdict.get_object().items():
                    try:
                        cmaps[str(name)] = _to_unicode_map(ref.get_object())
                    except Exception:
                        continue
        except Exception:
            cmaps = {}
        return cmaps

    def _content_hit(self, operands, op, state):
        cmap = getattr(state, "cmap", None)
        if not cmap or not self.entity_texts:
            return False
        mode = state.font_mode[0]
        strings = []
        if op == "TJ":
            arr = operands[0] if operands else []
            for it in arr:
                if isinstance(it, (ByteStringObject, TextStringObject)):
                    strings.append(_raw_bytes(it))
        else:
            for o in operands:
                if isinstance(o, (ByteStringObject, TextStringObject)):
                    strings.append(_raw_bytes(o))
        if not strings:
            return False
        text = _norm_text("".join(_decode_text(s, mode, cmap) for s in strings))
        if not text:
            return False
        return any(ent in text for ent in self.entity_texts)

    def _in_zones(self, p0, p1):
        """Внутри ли зон штампа отрезок/зона (RAW, y-up)."""
        if self.raw_zones is None:
            return True
        if not self.raw_zones:
            return False
        return any(_seg_hits_rect(p0, p1, z) for z in self.raw_zones)

    def _bounds_in_zones(self, bounds):
        if self.raw_zones is None:
            return True
        if not self.raw_zones:
            return False
        bx0, by0, bw, bh = bounds
        bx1, by1 = bx0 + bw, by0 + bh

        def _ov(z):
            zx, zy, zw, zh = z
            return not (bx1 < zx or zx + zw < bx0 or by1 < zy or zy + zh < by0)

        return any(_ov(z) for z in self.raw_zones)

    def _hit(self, p0, p1):
        for r in self.raw_rects:
            if _seg_hits_rect(p0, p1, r):
                return True
        return False

    def _show_advance(self, operands, op, state):
        mode, widths, dw = state.font_mode
        size, tc, tw, tz = state.size, state.tc, state.tw, state.tz
        adv = 0.0
        if op in ("Tj", "'", '"'):
            for o in operands:
                if isinstance(o, (ByteStringObject, TextStringObject)):
                    adv += _string_advance(_raw_bytes(o), mode, widths, dw, size, tc, tw, tz)
            return adv
        if op == "TJ":
            arr = operands[0] if operands else []
            for item in arr:
                if isinstance(item, (ByteStringObject, TextStringObject)):
                    adv += _string_advance(_raw_bytes(item), mode, widths, dw, size, tc, tw, tz)
                else:
                    try:
                        adv -= float(item) / 1000.0 * size
                    except Exception:
                        pass
            return adv
        return 0.0

    def _fonts_of(self, resources):
        fonts = {}
        try:
            fdict = resources.get("/Font") if resources is not None else None
            if fdict is not None:
                for name, ref in fdict.get_object().items():
                    try:
                        fonts[str(name)] = _font_mode_and_widths(ref.get_object())
                    except Exception:
                        continue
        except Exception:
            fonts = {}
        return fonts

    def process_stream(self, state, stream_obj, resources, depth):
        """Распарсить поток, выкинуть накрытый текст, вернуть данные обратно на месте."""
        if stream_obj is None or depth > 6:
            return
        try:
            cs = ContentStream(stream_obj, self.reader)
        except Exception:
            return
        ops = list(cs.operations)
        fonts = self._fonts_of(resources)
        self._stream_cmaps = self._cmaps_of(resources)

        new_ops = []
        path_pts = []  # точки текущего пути (для оценки размера «чернил»)
        for operands, operator in ops:
            op = _op_bytes(operator)

            if op == "q":
                state.stack.append(state.ictm)
                new_ops.append((operands, operator)); continue
            if op == "Q":
                if state.stack:
                    state.ictm = state.stack.pop()
                new_ops.append((operands, operator)); continue
            if op == "cm":
                m = tuple(_num(operands, k) for k in range(6))
                if None not in m:
                    state.ictm = _mul(state.ictm, m)
                new_ops.append((operands, operator)); continue
            if op == "BT":
                state.tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                state.tm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                new_ops.append((operands, operator)); continue
            if op == "Tf":
                try:
                    state.font_mode = fonts.get(str(operands[0]), ("byte", {}, 1000.0))
                    state.cmap = self._stream_cmaps.get(str(operands[0]), {})
                    state.size = float(operands[1])
                except Exception:
                    pass
                new_ops.append((operands, operator)); continue
            if op in ("rg", "g", "k", "sc"):
                is_cmyk = op == "k" or (op == "sc" and len(operands) == 4)
                state.fill_color = _to_rgb_simple(operands, is_cmyk)
                new_ops.append((operands, operator)); continue
            if op in ("RG", "G", "K", "SC"):
                is_cmyk = op == "K" or (op == "SC" and len(operands) == 4)
                state.stroke_color = _to_rgb_simple(operands, is_cmyk)
                new_ops.append((operands, operator)); continue
            if op == "CS" or op == "cs":
                # смена цветового пространства — сбрасываем неопределённый цвет
                state.fill_color = None
                state.stroke_color = None
                new_ops.append((operands, operator)); continue
            if op == "Tr":
                v = _num(operands, 0)
                if v is not None:
                    state.tr_mode = int(v)
                new_ops.append((operands, operator)); continue
            if op == "Tc":
                v = _num(operands, 0)
                if v is not None:
                    state.tc = v
                new_ops.append((operands, operator)); continue
            if op == "Tw":
                v = _num(operands, 0)
                if v is not None:
                    state.tw = v
                new_ops.append((operands, operator)); continue
            if op == "Tz":
                v = _first_num(operands)
                if v is not None:
                    state.tz = v
                new_ops.append((operands, operator)); continue
            if op == "TL":
                v = _num(operands, 0)
                if v is not None:
                    state.tl = v
                new_ops.append((operands, operator)); continue
            if op == "Td":
                m = tuple(_num(operands, k) for k in range(2))
                if None not in m:
                    state.tlm = _mul(state.tlm, (1.0, 0.0, 0.0, 1.0, m[0], m[1]))
                    state.tm = state.tlm
                new_ops.append((operands, operator)); continue
            if op == "TD":
                m = tuple(_num(operands, k) for k in range(2))
                if None not in m:
                    state.tl = -m[1]
                    state.tlm = _mul(state.tlm, (1.0, 0.0, 0.0, 1.0, m[0], m[1]))
                    state.tm = state.tlm
                new_ops.append((operands, operator)); continue
            if op == "Tm":
                m = tuple(_num(operands, k) for k in range(6))
                if None not in m:
                    state.tlm = m
                    state.tm = m
                new_ops.append((operands, operator)); continue
            if op == "T*":
                state.tlm = _mul(state.tlm, (1.0, 0.0, 0.0, 1.0, 0.0, -state.tl))
                state.tm = state.tlm
                new_ops.append((operands, operator)); continue

            if op in ("Tj", "TJ", "'", '"'):
                if op in ("'", '"'):
                    # '/" выполняют T* в начале операции
                    state.tlm = _mul(state.tlm, (1.0, 0.0, 0.0, 1.0, 0.0, -state.tl))
                    state.tm = state.tlm
                combined = _mul(state.ictm, state.tm)
                p0 = (combined[4], combined[5])
                w_adv = self._show_advance(operands, op, state)
                p1 = (combined[4] + combined[0] * w_adv,
                      combined[5] + combined[1] * w_adv)
                fill_paints = state.tr_mode in (0, 2, 4, 6)
                stroke_paints = state.tr_mode in (1, 2, 5, 6)
                ink_text = ((fill_paints and _is_ink(state.fill_color)) or
                            (stroke_paints and _is_ink(state.stroke_color)) or
                            (state.tr_mode == 0 and _is_ink(state.fill_color)))
                # короткий синий текст — подпись; длинный — техническая
                # подпись на чертеже, её не трогаем. На листе с зонами —
                # только внутри них; без зон (A4) — как раньше, глобально
                if (self._hit(p0, p1) or (ink_text and w_adv <= INK_TEXT_MAX_ADV
                                          and self._in_zones(p0, p1))
                        or self._content_hit(operands, op, state)):
                    self.blanked += 1
                    new_ops.append(([ByteStringObject(b"")], b"Tj"))
                else:
                    new_ops.append((operands, operator))
                # продвигается только Tm (матрица текущей позиции);
                # Tlm (начало строки) не меняется — этого требует PDF spec
                state.tm = _mul(state.tm, (1.0, 0.0, 0.0, 1.0, w_adv, 0.0))
                continue

            if op in ("f", "F", "f*", "S", "s", "B", "b", "B*", "b*"):
                fill = op in ("f", "F", "f*", "B", "b", "B*", "b*")
                stroke = op in ("S", "s", "B", "b", "B*", "b*")
                ink = ((fill and _is_ink(state.fill_color)) or
                       (stroke and _is_ink(state.stroke_color)))
                if ink and path_pts:
                    xs = [p[0] for p in path_pts]
                    ys = [p[1] for p in path_pts]
                    # только компактный штрих (подпись): трассы, размерные
                    # линии и выноски крупнее — это содержимое чертежа;
                    # и только внутри зон штампа, если они заданы
                    if (is_compact_ink(max(xs) - min(xs), max(ys) - min(ys))
                            and self._bounds_in_zones((min(xs), min(ys),
                                                       max(xs) - min(xs),
                                                       max(ys) - min(ys)))):
                        self.blanked += 1
                        new_ops.append(([], b"n"))
                        path_pts = []
                        continue
                path_pts = []
                new_ops.append((operands, operator)); continue

            # точки текущего пути — чтобы на закрашивании оценить размер
            if op in ("m", "l", "c", "v", "y"):
                try:
                    nums = [float(v) for v in operands]
                    for i in range(0, len(nums) - 1, 2):
                        path_pts.append((nums[i], nums[i + 1]))
                except Exception:
                    pass
                new_ops.append((operands, operator)); continue
            if op == "re":
                try:
                    x, y, w, h = (float(v) for v in operands[:4])
                    path_pts.extend(((x, y), (x + w, y),
                                     (x + w, y + h), (x, y + h)))
                except Exception:
                    pass
                new_ops.append((operands, operator)); continue
            if op == "n":
                path_pts = []
                new_ops.append((operands, operator)); continue

            if op == "Do":
                name = str(operands[0]) if operands else None
                xobj = None
                try:
                    xo_dict = resources.get("/XObject") if resources is not None else None
                    if xo_dict is not None:
                        ref = xo_dict.get_object().get(name)
                        if ref is not None:
                            xobj = ref.get_object()
                except Exception:
                    xobj = None
                if xobj is not None and str(xobj.get("/Subtype", "")) == "/Form":
                    sub_res = xobj.get("/Resources")
                    sub_res = sub_res.get_object() if sub_res is not None else resources
                    matrix = xobj.get("/Matrix")
                    if matrix is not None:
                        try:
                            m = tuple(float(v) for v in matrix)
                        except Exception:
                            m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                    else:
                        m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                    sub_state = _FlowState(_mul(state.ictm, m))
                    saved_cmaps = self._stream_cmaps
                    try:
                        self.process_stream(sub_state, xobj, sub_res, depth + 1)
                    finally:
                        self._stream_cmaps = saved_cmaps
                new_ops.append((operands, operator)); continue

            new_ops.append((operands, operator))

        cs.operations = new_ops
        try:
            stream_obj.set_data(cs.get_data())
        except Exception:
            pass


def scrub_text_outside_rects(reader, page, raw_rects, entity_texts=None, raw_zones=None):
    """Удаляет текстовые операции страницы, попадающие в raw_rects или несущие сущности.

    raw_rects — зоны редактирования в пользовательском пространстве страницы
    (абсолютные координаты, y вверх). entity_texts — нормализованные строки
    обнаруженных сущностей: их glyph-операции выбрасываются и без попадания
    в прямоугольники (позиционная проверка страдает от CAD-СТ-стека).
    raw_zones — зоны штампа в тех же координатах: «чернила» выкрашиваются
    только внутри (None — глобально, [] — не выкрашивать вовсе).
    Потоки модифицируются на месте. Возвращает число выброшенных операций.
    Вызывать ДО наложения белого оверлея; при любой ошибке страница
    остаётся с исходным текстом (оверлей всё равно закроет визуально).
    """
    if not raw_rects and not entity_texts and raw_zones is None:
        return 0
    try:
        contents = page.get("/Contents")
    except Exception:
        return 0
    if contents is None:
        return 0
    resources = page.get("/Resources")
    resources = resources.get_object() if resources is not None else None
    scrubber = _Scrubber(reader, raw_rects, entity_texts or (), raw_zones=raw_zones)
    try:
        if isinstance(contents, ArrayObject):
            refs = list(contents)
        else:
            refs = [contents]
        state = _FlowState((1.0, 0.0, 0.0, 1.0, 0.0, 0.0))
        for ref in refs:
            try:
                stream_obj = ref.get_object()
            except Exception:
                continue
            scrubber.process_stream(state, stream_obj, resources, 0)
    except Exception:
        return scrubber.blanked
    return scrubber.blanked
