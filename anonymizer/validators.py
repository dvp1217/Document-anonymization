# -*- coding: utf-8 -*-
"""Проверка контрольных сумм российских реквизитов и банковских карт.

Зачем: число «похоже на ИНН» ещё не значит, что это ИНН. Контрольная сумма
отсекает случайные длинные числа (номера чертежей, артикулы, спецификации)
и позволяет находить реквизиты без слова-метки рядом («ИНН», «СНИЛС»).
Только стандартная библиотека, никаких зависимостей.
"""


def _digits(value):
    return [int(c) for c in str(value) if c.isdigit()]


def inn_valid(value) -> bool:
    """ИНН: 10 цифр (юрлицо) или 12 цифр (физлицо / ИП)."""
    d = _digits(value)
    if len(d) == 10:
        k = (2, 4, 10, 3, 5, 9, 4, 6, 8)
        return sum(a * b for a, b in zip(k, d[:9])) % 11 % 10 == d[9]
    if len(d) == 12:
        k1 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
        k2 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
        c1 = sum(a * b for a, b in zip(k1, d[:10])) % 11 % 10
        c2 = sum(a * b for a, b in zip(k2, d[:11])) % 11 % 10
        return c1 == d[10] and c2 == d[11]
    return False


def snils_valid(value) -> bool:
    """СНИЛС: 11 цифр, последние две — контрольное число."""
    d = _digits(value)
    if len(d) != 11:
        return False
    s = sum(d[i] * (9 - i) for i in range(9))
    if s < 100:
        c = s
    elif s in (100, 101):
        c = 0
    else:
        c = s % 101
        if c in (100, 101):
            c = 0
    return c == d[9] * 10 + d[10]


def ogrn_valid(value) -> bool:
    """ОГРН (13 цифр) или ОГРНИП (15 цифр)."""
    d = _digits(value)
    s = "".join(str(x) for x in d)
    if len(d) == 13:
        return int(s[:12]) % 11 % 10 == d[12]
    if len(d) == 15:
        return int(s[:14]) % 13 % 10 == d[14]
    return False


def luhn_valid(value) -> bool:
    """Алгоритм Луна — номера банковских карт (13–19 цифр)."""
    d = _digits(value)
    if not 13 <= len(d) <= 19:
        return False
    total = 0
    for i, x in enumerate(reversed(d)):
        if i % 2 == 1:
            x *= 2
            if x > 9:
                x -= 9
        total += x
    return total % 10 == 0
