# -*- coding: utf-8 -*-
"""Запуск из корня репозитория:  python -m unittest discover -s tests -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from anonymizer import validators as V
from anonymizer.extra_detectors import detect_extra


def found(text):
    return [e.text for e in detect_extra(text)]


class ValidatorsTest(unittest.TestCase):
    def test_inn(self):
        self.assertTrue(V.inn_valid("7707083893"))
        self.assertFalse(V.inn_valid("7707083894"))
        self.assertTrue(V.inn_valid("500100732259"))
        self.assertFalse(V.inn_valid("500100732258"))

    def test_snils(self):
        self.assertTrue(V.snils_valid("112-233-445 95"))
        self.assertFalse(V.snils_valid("112-233-445 96"))

    def test_ogrn(self):
        self.assertTrue(V.ogrn_valid("1027700132195"))
        self.assertFalse(V.ogrn_valid("1027700132196"))

    def test_luhn(self):
        self.assertTrue(V.luhn_valid("4111 1111 1111 1111"))
        self.assertFalse(V.luhn_valid("4111 1111 1111 1112"))


class ExtraDetectorsTest(unittest.TestCase):
    def test_card(self):
        self.assertIn("4111 1111 1111 1111", found("Карта 4111 1111 1111 1111 выдана"))
        self.assertEqual(found("Карта 4111 1111 1111 1112"), [])

    def test_snils(self):
        self.assertIn("112-233-445 95", found("СНИЛС 112-233-445 95"))
        self.assertEqual(found("СНИЛС 112-233-445 96"), [])

    def test_inn12(self):
        self.assertIn("500100732259", found("ИНН 500100732259"))
        self.assertEqual(found("Артикул 500100732258"), [])

    def test_plate(self):
        self.assertIn("А123ВС77", found("Автомобиль А123ВС77 белого цвета"))

    def test_birth_date_only_with_label(self):
        self.assertIn("12.03.1985", found("Дата рождения: 12.03.1985"))
        self.assertEqual(found("Договор от 12.03.2024"), [])
        self.assertIn("1985 г.р.", found("Иванов, 1985 г.р."))

    def test_types_filter(self):
        self.assertEqual(detect_extra("СНИЛС 112-233-445 95", {"fio"}), [])


if __name__ == "__main__":
    unittest.main()
