# -*- coding: utf-8 -*-
"""Регрессионные тесты v1.1.2 (утечки на титульных/утверждающих листах).

Запуск из корня репозитория:  python -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from anonymizer.ai_engine import LocalAIEngine
from anonymizer.graphics_guard import _is_anchor_word
from anonymizer.pdf_processor import _coherent_hits, _slot_h

R = namedtuple("R", "x0 y0 x1 y1")


def fio_in(text):
    return [e.text for e in LocalAIEngine().detect(text) if e.type == "fio"]


class AnchorWordTest(unittest.TestCase):
    """Якоря штампа — по «ядру» слова, без ложных совпадений подстрокой."""

    def test_real_anchors(self):
        for w in ("Разраб", "Разраб.", "Проверил", "Н.контр.", "Т.контр.",
                  "ГИП", "Утверждаю", "Согласовано", "Подп", "Подп.",
                  "Подпись", "Взам.", "Инв.", "инв", "контр"):
            self.assertTrue(_is_anchor_word(w), w)

    def test_false_anchors(self):
        # раньше «подп» матчился внутри «Подраздел», «инв» — внутри
        # «инв.номер», и фиктивные зоны штампа блокировали зачистку чернил
        for w in ("Подраздел", "инв.номер", "Подписантство", "инвентаризация",
                  "наименование", "проверочный", "воспоминание"):
            self.assertFalse(_is_anchor_word(w), w)


class InitialsFioTest(unittest.TestCase):
    """Инициалы + фамилия в графе подписи (утверждающий блок)."""

    def test_role_wrapped_on_next_line(self):
        # «А.А. Мавлитов» в графе подписи, должность перенесена строкой ниже —
        # раньше кандидат отбрасывался и ФИО оставалось в файле
        t = ("Заместитель генерального"
             + " " * 30
             + "А.А. Мавлитов\nдиректора - директор\nпо проектированию")
        self.assertIn("А.А. Мавлитов", fio_in(t))

    def test_simple_initials(self):
        self.assertIn("А.А. Мавлитов", fio_in("А.А. Мавлитов"))
        self.assertIn("И.И. Иванов", fio_in("И.И. Иванов проверил"))

    def test_function_word_not_fio(self):
        # «А.Л. Генеральный» — инициалы + должность вместо фамилии
        self.assertEqual(fio_in("А.Л. Генеральный директор"), [])
        self.assertEqual(fio_in("М.П. Генеральный"), [])


class CoherentHitsTest(unittest.TestCase):
    """Связность строк многострочной сущности в display-координатах."""

    def test_two_cluster_header(self):
        # титул: название (2 строки) + надпись логотипа (2 строки) —
        # рядом на одном «горизонте», но отдельными кластерами
        h1, h2 = R(220, 65, 563, 82), R(221, 84, 518, 101)
        l1, l2 = R(91, 84, 139, 90), R(80, 94, 160, 105)
        per = [[(h1, h1)], [(h2, h2)], [(l1, l1)], [(l2, l2)]]
        max_jump = 4.0 * _slot_h([[h1], [h2], [l1], [l2]])
        out = _coherent_hits(per, max_jump)
        self.assertEqual(len(out), 4)

    def test_stitched_candidate_dropped(self):
        # «Ахметов» из штампа + «Ведомость» из таблицы далеко друг от друга
        a, b = R(400, 700, 460, 716), R(100, 200, 200, 216)
        per = [[(a, a)], [(b, b)]]
        max_jump = 4.0 * _slot_h([[a], [b]])
        self.assertEqual(_coherent_hits(per, max_jump), [])

    def test_repeated_occurrences(self):
        # оба повтора многострочного блока должны сохраниться
        a1, b1 = R(100, 100, 300, 116), R(100, 120, 300, 136)
        a2, b2 = R(100, 500, 300, 516), R(100, 520, 300, 536)
        per = [[(a1, a1), (a2, a2)], [(b1, b1), (b2, b2)]]
        max_jump = 4.0 * _slot_h([[a1, a2], [b1, b2]])
        out = _coherent_hits(per, max_jump)
        self.assertEqual(len(out), 4)

    def test_single_part_returns_all(self):
        a, b = R(0, 0, 10, 10), R(900, 900, 910, 910)
        out = _coherent_hits([[(a, a), (b, b)]], 4.0)
        self.assertEqual(len(out), 2)


try:
    import pymupdf  # noqa: F401
    HAS_FITZ = True
except ImportError:
    try:
        import fitz  # noqa: F401
        HAS_FITZ = True
    except ImportError:
        HAS_FITZ = False


@unittest.skipUnless(HAS_FITZ, "PyMuPDF не установлен")
class EndToEndTest(unittest.TestCase):
    """Сквозной прогон: титул с эмблемой-вектором и многострочной организацией."""

    def test_title_page_cleanup(self):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        from anonymizer.pdf_processor import PDFProcessor

        doc = fitz.open()
        # повёрнутый титул (как в реальном документе): raw-пространство
        # «боковое», строки идут вдоль вертикали, в display — обычные
        page = doc.new_page(width=842, height=595)
        page.set_rotation(270)
        # «эмблема» — компактный синий векторный треугольник в display-углу
        # логотипа: display (30..90, 30..90) == raw (752..812, 30..90)
        shape = page.new_shape()
        shape.draw_polyline([fitz.Point(752, 30), fitz.Point(812, 30),
                             fitz.Point(782, 90), fitz.Point(752, 30)])
        shape.finish(color=(0.1, 0.2, 0.8), fill=(0.1, 0.2, 0.8), width=1)
        shape.commit()
        # многострочный блок организации (два кластера, как название+логотип):
        # точка вставки = (842 - display_y_base, display_x_start)
        for dx, dy, line, fs in (
                (100, 78, "Общество с ограниченной ответственностью", 11),
                (100, 97, "Инженерный Центр Энергопрогресс", 11),
                (40, 88, "ИНЖЕНЕРНЫЙ ЦЕНТР", 9),
                (40, 103, "ЭНЕРГОПРОГРЕСС", 9),
                # обычный технический текст — должен остаться
                (100, 300, "Раздел 3. Общие данные", 11)):
            page.insert_text(fitz.Point(842 - dy, dx), line,
                             fontname="china-s", fontsize=fs, rotate=270)
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "title.pdf")
        dst = os.path.join(tmp, "title_out.pdf")
        doc.save(src)
        doc.close()

        res = PDFProcessor().process(src, dst, enabled_types=None)
        out = fitz.open(dst)
        text = out[0].get_text("text")
        # векторная эмблема должна быть удалена (зона логотипа + чернила)
        from anonymizer.pdf_processor import _is_ink_color
        ink_left = sum(1 for d in out[0].get_drawings()
                       if _is_ink_color(d.get("color")) or _is_ink_color(d.get("fill")))
        out.close()
        self.assertNotIn("Энергопрогресс", text)
        self.assertNotIn("ЭНЕРГОПРОГРЕСС", text)
        self.assertIn("Общие данные", text)
        self.assertEqual(ink_left, 0)
        self.assertGreaterEqual(res["redacted"], 1)


if __name__ == "__main__":
    unittest.main()
