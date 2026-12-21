# -*- coding: utf-8 -*-
"""Дополнительные детекторы 1.1.1 (дополняют detector.py, ничего в нём не меняют).

Что находит (все — тип «requisites», то есть управляются существующей галочкой):
  * номера банковских карт (16 цифр + проверка по алгоритму Луна);
  * СНИЛС в формате 123-456-789 01 (+ проверка контрольного числа);
  * ИНН физлица из 12 цифр без метки (+ проверка контрольной суммы);
  * государственные номера автомобилей (А123ВС77);
  * дата рождения — только рядом со словами «дата рождения», «д.р.», «родился»
    и в виде «1985 г.р.» (обычные даты в штампах и договорах не трогаем).
"""
import re

from .detector import Entity
from . import validators as V

_LETTERS = "АВЕКМНОРСТУХ"  # буквы, допустимые на российских номерах

_CARD = re.compile(r"(?<![\d.,])(?:\d{4}[ \-\u00a0]?){3}\d{4}(?![\d])")
_SNILS = re.compile(r"(?<![\d])\d{3}[- ]\d{3}[- ]\d{3}[ \-]\d{2}(?![\d])")
_INN12 = re.compile(r"(?<![\d.,])\d{12}(?![\d]|[.,]\d)")
_PLATE = re.compile(
    r"(?<![А-ЯЁA-Z0-9])[" + _LETTERS + r"][ \u00a0]?\d{3}[ \u00a0]?[" + _LETTERS +
    r"]{2}[ \u00a0]?\d{2,3}(?!\d)"
)

_MONTHS = (
    "января|февраля|марта|апреля|мая|июня|июля|августа|"
    "сентября|октября|ноября|декабря"
)
_DATE_NUM = r"(?:0?[1-9]|[12]\d|3[01])[.\-/](?:0?[1-9]|1[0-2])[.\-/](?:19|20)?\d{2}"
_DATE_TXT = r"[«\"]?\d{1,2}[»\"]?\s+(?:" + _MONTHS + r")\s+(?:19|20)\d{2}"
_BIRTH_LABELED = re.compile(
    r"(?:дата\s+рождения|д\.\s?р\.|рожд\.?|родил(?:ся|ась))[\s:,\-]*"
    r"((?:" + _DATE_NUM + r"|" + _DATE_TXT + r")(?:\s?г(?:ода|\.)?)?)",
    re.IGNORECASE,
)
_BIRTH_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}\s?г\.?\s?р\.?")


def _wanted(enabled_types) -> bool:
    return enabled_types is None or "requisites" in enabled_types


def detect_extra(text: str, enabled_types=None):
    """Вернуть список Entity (тип requisites) по дополнительным правилам."""
    if not text or not _wanted(enabled_types):
        return []
    out = []

    def add(m, group=0, conf=0.95):
        s, e = m.start(group), m.end(group)
        out.append(Entity(text[s:e], "requisites", s, e, conf))

    for m in _CARD.finditer(text):
        if V.luhn_valid(m.group(0)):
            add(m, conf=0.97)
    for m in _SNILS.finditer(text):
        if V.snils_valid(m.group(0)):
            add(m, conf=0.97)
    for m in _INN12.finditer(text):
        if V.inn_valid(m.group(0)):
            add(m, conf=0.9)
    for m in _PLATE.finditer(text):
        add(m, conf=0.9)
    for m in _BIRTH_LABELED.finditer(text):
        add(m, group=1, conf=0.95)
    for m in _BIRTH_YEAR.finditer(text):
        add(m, conf=0.9)

    out.sort(key=lambda x: x.start)
    return out
