# -*- coding: utf-8 -*-
"""Детектор персональных данных и реквизитов (правила + словари).

Типы сущностей:
  fio         — ФИО (фамилия, имя, отчество, инициалы)
  org         — названия организаций
  requisites  — реквизиты (ИНН, ОГРН, КПП, СНИЛС, паспорт, счета, БИК, телефон, email)
  city        — названия городов
  street      — улицы и адреса
  signature   — подписи (подпись, /ФИО/, линии, М.П.)
  money       — денежные суммы (цифрами и прописью, с валютой)
"""
import re
from dataclasses import dataclass, asdict
from .dictionaries import CITIES, STREET_TYPES, ORG_FORMS, STOP_WORDS

# Предкомпилированные паттерны городов (иначе ~196 re.compile на каждую страницу).
# Порядок обхода совпадает с исходным — результат детекции не меняется.
_CITY_PATTERNS = None


def _city_patterns():
    global _CITY_PATTERNS
    if _CITY_PATTERNS is None:
        pats = []
        for city in CITIES:
            c = city.strip()
            if len(c) < 4:
                continue
            parts = []
            for w in c.split():
                lw = len(w)
                if lw >= 6:
                    parts.append(re.escape(w[:-2]) + r"[а-яё]{0,6}")
                elif lw == 5:
                    parts.append(re.escape(w[:-1]) + r"[а-яё]{0,3}")
                else:
                    parts.append(re.escape(w))
            try:
                pats.append(re.compile(r"\b" + r"[\s\u00a0]+".join(parts) + r"\b"))
            except Exception:
                continue
        _CITY_PATTERNS = tuple(pats)
    return _CITY_PATTERNS


# Паттерны, которые раньше компилировались на каждый вызов detect_entities
_ORG_EXT = re.compile(
    r"^[^\S\n]*\n(?:[ \t]*[А-ЯЁA-Z][А-ЯЁA-Z0-9/«»()&\- ]{2,58}[ \t]*(?:\n|$)){1,2}"
)
_STD_LINE = re.compile(
    r"^(ГОСТ|СП|СНиП|СанПиН|ТУ|СТО|ВСН|ОСТ|ПНСТ|РД|ISO|DN|PN)\b", re.IGNORECASE)
_TOK = re.compile(r"[^\s]+")
_WS_ONLY = re.compile(r"[ \t\xa0]*")


@dataclass
class Entity:
    text: str
    type: str  # fio | org | requisites | city | street | signature
    start: int
    end: int
    confidence: float = 1.0

    def to_dict(self):
        return asdict(self)


# ---------- Регулярные выражения ----------

# ФИО: Фамилия Имя [Отчество] (2-4 слова, жадно с обрезкой стоп-слов по краям)
_FIO_FULL = re.compile(
    r"\b[А-ЯЁ][а-яё]{2,}(?:\s+[А-ЯЁ][а-яё]{2,}){1,3}\b"
)
# Инициалы: И.И. Иванов / Иванов И.И. / И. Иванов
_FIO_INIT = re.compile(
    r"\b(?:[А-ЯЁ]\.\s*){1,3}[А-ЯЁ][а-яё]{2,}\b"
    r"|\b[А-ЯЁ][а-яё]{2,}\s+(?:[А-ЯЁ]\.\s*){1,3}"
    r"|\b[А-ЯЁ]\.\s*[А-ЯЁ][а-яё]{2,}\b"
)
# ФИО в скобках/через слэш (типично для подписей): /Иванов И.И./
_FIO_SLASH = re.compile(r"/\s*[^/\n]{2,60}?\s*/")


def _slash_inner_is_fio(inner: str) -> bool:
    """Содержимое между слэшами похоже на ФИО, а не на технический шифр.

    /Иванов И.И./, /Петров П.П./ — да; /1 до ТК20-7/, /с №373, от ТК 20-7/,
    / группа рабочей среды…032/, ∅273/400 — нет (цифры, строчные слова,
    обозначения трасс). Раньше этот паттерн считал «фамилией» всё что
    угодно между двумя слэшами и вырезал куски текста по 20–40 символов.
    """
    t = inner.strip()
    if len(t) < 2 or len(t) > 60:
        return False
    if any(ch.isdigit() for ch in t):
        return False
    t = t.rstrip(". ").strip()
    if len(t) < 2:
        return False
    if not (t[0].isalpha() and t[0].isupper()):
        return False
    if not t[-1].isalpha():
        return False
    # обязателен хотя бы один «фамильный» словообразный корень: Иванов, Петров
    if not re.search(r"[А-ЯЁ][а-яё]{2,}", t):
        return False
    return not _is_stop(t)
# Разрядка символов в CAD-подобных PDF: «А .Б .» вместо «А.Б.»
_SPACED_INITIALS = re.compile(
    r"(?<![А-ЯЁA-Z])[А-ЯЁ](?:\s*\.\s*[А-ЯЁ]){1,3}\s*\.?"
)
# Слова-маркеры должностей в штампах (для поиска фамилии рядом)
_MARKER_WORD = re.compile(
    r"(?:ГИПП?|Разраб\b\.?|Проверил\w*|Н\s*\.\s*контр\w*|Н\.?контр\w*|"
    r"главн\w*\s+инж\w*(?:\s+проекта)?|согласовал\w*|утвердил\w*|"
    # «Нач .отд .», «Нач. отд.», «начальник отдела» — маркер штампа:
    # без него фамилия за «Нач. отд.» не считалась подписью
    r"нач\s*\.?\s*отд\w*\s*\.?|начальник\w*\s+отдела?)",
    re.IGNORECASE,
)
# Слово с заглавной + строчные (как фамилия)
_CAP_WORD = re.compile(r"\b[А-ЯЁ][а-яё]{2,}\b")
# Слова, которые фамилией быть не могут (штампы/служебные)
_SURNAME_GUARD = {
    "общие", "данные", "формат", "лист", "листы", "стадия", "зам", "взаим",
    "копия", "инв", "изм", "док", "таблица", "примечание", "расчет", "расчёт",
    "комментарий", "примен", "коп", "подл", "взам", "добавление", "реконструкция",
    "возведение", "технологические", "решения", "требования", "замечания",
    "назначение", "осуществление", "разработка", "проведение", "утверждение",
    "согласование", "оформление", "составление", "подготовка", "выполнение",
    "оказание", "передача", "приемка", "приёмка", "контроль", "ведение",
    "проверка", "проверки", "изменение", "расторжение", "консервация",
}
# Фамилия рядом с короткой датой в ячейке подписи: «Фамилия 06.25».
# Группы позволяют проверить дату (месяц ≤ 12) и саму «фамилию» — раньше
# сюда попадали «Сборный 22.04» и другие технические подписи.
_SURNAME_DATE = re.compile(
    r"\b([А-ЯЁ][а-яё]{2,})(?:\s+([А-ЯЁ][а-яё.]{1,4}))?[\s\u00a0]+(\d{2})\.(\d{2})(?:\.(\d{2,4}))?\b"
)
# Маркер должности в блоке подписи/утверждения (для поиска инициалов рядом)
_TITLE_MARKER = re.compile(
    r"\b(?:главн\w*\s+инж\w*(?:\s+проекта)?|инж\w*\s+проекта|ГИП|"
    r"разраб\w*|провер\w*|утверд\w*|исполн\w*|согл\w*|"
    r"н\.?\s*контр\w*|нач\w*\s+отд\w*)",
    re.IGNORECASE,
)
# Голые инициалы: «А.Б», «А. Б.», «А.Б.»
_INITIALS = re.compile(r"(?<![А-ЯЁA-Z])[А-ЯЁ]\.\s?[А-ЯЁ]\.?")
# Суффиксы отчества (муж./жен.) и типичные окончания фамилий —
# якоря «это действительно ФИО», отсекающие «Предоставлять Автору»,
# «Ответственность Сторон», «Подписанием Договора».
_PATRONYMIC_END = re.compile(r"(?:ович|евич|ич|ична|овна|евна)\w{0,3}$", re.IGNORECASE)
_SURNAME_END = re.compile(
    r"(?:ов|ев|ёв|ин|ын|ский|ская|цкий|цкая|ова|ева|ина|ына|ой|ая|ых|их|ого|ему|его)$",
    re.IGNORECASE,
)


def _looks_like_fio(words) -> bool:
    """words — список слов кандидата: хотя бы одно — отчество, либо первое — фамилия."""
    for w in words:
        if _PATRONYMIC_END.search(w.lower()):
            return True
    if words and _SURNAME_END.search(words[0].lower()):
        return True
    return False


# Фамилия, стоящая в штампе отдельной строкой: «…ПодписьДата / Савельева /
# 06.25 … Коровкин …». В раскладке pdfminer (fallback-бэкенд на Android) такие
# фамилии не попадают в общие правила ФИО — рядом нет ни имени, ни отчества,
# ни даты в одной строке, только слово-маркер должности где-то выше.
_STAMP_SURNAME = re.compile(r"\n[ \u00a0]*([А-ЯЁ][а-яё]{3,})[ \u00a0]*\n")
_STAMP_DATE = re.compile(r"\b\d{2}\.\d{2}\b")

# Организации: ООО «...», АО "...", ИП Иванов..., «...» с контекстом.
# Длинные формулировки первыми; связь \s (включая переносы строк).
_WS = r"[\s\u00a0]+"
_MULTIWORD_FORMS = [
    "общества с ограниченной ответственностью",
    "общество с ограниченной ответственностью",
    "открытого акционерного общества",
    "открытое акционерное общество",
    "закрытого акционерного общества",
    "закрытое акционерное общество",
    "публичного акционерного общества",
    "публичное акционерное общество",
    "акционерное общество",
    "некоммерческая организация",
    "некоммерческое партнерство",
    "обществом с ограниченной ответственностью",
    "открытым акционерным обществом",
    "закрытым акционерным обществом",
    "публичным акционерным обществом",
    "акционерным обществом",
    "некоммерческой организацией",
    "некоммерческим партнерством",
]
_SHORT_FORMS = ("ООО|АО|ПАО|ЗАО|ОАО|НАО|ИП|НКО|АНО|ГБУ|МБУ|МУП|ГУП|ФГУП|ФБУ|ФГБУ|ФАО|ФГУ|ФГБОУ|ФГАОУ|МКУ|ГКУ|КФХ|ТСЖ|ТСН|АСРО|СРО|НП")
_FORMS = (
    "(?:"
    + "|".join(_WS.join(re.escape(word) for word in w.split()) for w in _MULTIWORD_FORMS)
    + "|" + _SHORT_FORMS + ")"
)
_ORG_QUOTED = re.compile(
    r"\b" + _FORMS + _WS +
    r"(?:«[^»]{2,80}»|\"[^\"]{2,80}\"|'[^']{2,80}'|(?-i:[А-ЯЁA-Z])[^\n,;]{2,80})",
    re.IGNORECASE,
)
_ORG_WORD = re.compile(
    r"\b" + _FORMS + _WS + r"(?-i:[А-ЯЁA-Z])[А-Яа-яЁёA-Za-z0-9«»\- ]{1,60}",
    re.IGNORECASE,
)
# Имя организации целиком КАПСОМ в кавычках: «СОВЕТ ПРОЕКТИРОВЩИКОВ»
_ORG_CAPS_QUOTED = re.compile(
    r"«(?!ГОСТ(?![А-ЯЁ])|СНиП|СанПиН|СП|ТУ|СТО|РД|ВСН|ОСТ|ПНСТ)[A-ZА-ЯЁ0-9][A-ZА-ЯЁ0-9 .\-\r\n]{3,60}»"
    r"|\"(?!ГОСТ(?![А-ЯЁ])|СНиП|СанПиН|СП|ТУ|СТО|РД|ВСН|ОСТ|ПНСТ)[A-ZА-ЯЁ0-9][A-ZА-ЯЁ0-9 .\-\r\n]{3,60}\""
)
# Название в кавычках в любом регистре: «Название» (вне правовой формы)
_ORG_QUOTED_ANYCASE = re.compile(
    r"«(?!ГОСТ(?![А-ЯЁ])|СНиП|СанПиН|СП|ТУ|СТО|РД|ВСН|ОСТ|ПНСТ)[А-ЯЁA-Z][^»]{2,80}»"
    r"|\"(?!ГОСТ(?![А-ЯЁ])|СНиП|СанПиН|СП|ТУ|СТО|РД|ВСН|ОСТ|ПНСТ)[А-ЯЁA-Z][^\"]{2,80}\""
)
# «Филиал <Название>» — организация без правовой формы
_ORG_FILIAL = re.compile(
    r"\bфилиал\w*" + _WS + r"(?:«[^»]{2,80}»|\"[^\"]{2,80}\"|(?-i:[А-ЯЁA-Z])[^\n,;]{2,80})",
    re.IGNORECASE,
)
# Филиалы/предприятия-«сети»: строка вида «Городские тепловые сети» —
# имя филиала ставится отдельной строкой без правовой формы (аналоги
# муниципальных предприятий тепловых сетей). Только именительный падеж:
# родительный «тепловых сетей» («решения тепловых сетей»,
# «магистральные тепловые сети») — не организация.
_ORG_UTILITY_NETWORKS = re.compile(
    r"\b(?:[А-ЯЁA-Z][А-Яа-яЁёA-Za-z\-]*(?:ские|цкие)[\s\u00a0]+){1,2}"
    r"тепловые[\s\u00a0]+сети\b",
)
# «Филиал» непосредственно перед названием организации уходит вместе с ним
_FILIAL_BACK = re.compile(r"филиал\w*[\s\u00a0]*$", re.IGNORECASE)

# Одиночные слова в кавычках, которые являются ролями/штампами, а не организациями:
# «Заказчик», «Автор», «УТВЕРЖДАЮ», «СОГЛАСОВАНО» и т.п. Вырезание их делает
# документ нечитаемым, данных они не несут.
_QUOTED_ROLES = {
    "заказчик", "заказчика", "заказчиком", "автор", "автора", "автором",
    "подрядчик", "подрядчика", "исполнитель", "исполнителя", "поставщик",
    "покупатель", "покупателя", "стороны", "сторона", "утверждаю", "утверждает",
    "утвердил", "утверждено", "согласовано", "согласован", "согласована",
    "одобрено", "исполнено", "получено", "выдано",
    "договор", "контракт", "приложение", "протокол", "смета", "спецификация",
}

# Прилагательные-топонимы + аббревиатура («Набережночелнинская ТЭЦ»):
# название предприятия в форме «прилагательное + ТЭЦ/ГРЭС/…».
_TOPONYM_ADJ = r"[А-ЯЁ][а-яё]{2,}(?:нск|цк|овск|евск|инск|анск|янск|мск|жск|вск)[а-яё]{1,4}"
_ORG_ADJ_POWER = re.compile(
    r"\b" + _TOPONYM_ADJ + r"[\s\u00a0]+(?:ТЭЦ|ГРЭС|ГЭС|АЭС|СЭС)\b"
)

# «Название» после слов Организация/Компания/Предприятие
_ORG_CONTEXT = re.compile(
    r"\b(?:организац\w*|компани\w*|предприяти\w*|учреждени\w*|фонд\w*|фирм\w*|завод\w*|фабрик\w*)"
    r"[\s\u00a0]*(?:«[^»]{2,80}»|\"[^\"]{2,80}\")",
    re.IGNORECASE,
)
# Контекст непосредственно перед открывающей кавычкой: номер документа/ГОСТ
# (ГОСТ, СНиП, приказ, «Таможенного союза», программное обеспечение…) —
# значит в кавычках название документа, а не организации.
_DOC_QUOTE_CTX = re.compile(
    r"(?:ГОСТ|СНиП|СанПиН|ТР\s*ТС|\bРД\b|\bПД\b|\bСП\s|приказ\w*|регламент\w*"
    r"|союза|программ\w*|каталог\w*|стандарт\w*|справочник\w*|№"
    r"|\d+\.\d+\.\d+|\d+-\d+)\s*$"
)

# Реквизиты
_REQUISITES = [
    ("inn", re.compile(r"\bИНН\s*:?\s*(\d{10}|\d{12})\b", re.IGNORECASE)),
    ("ogrn", re.compile(r"\bОГРН\s*:?\s*(\d{13}|\d{15})\b", re.IGNORECASE)),
    ("kpp", re.compile(r"\bКПП\s*:?\s*(\d{9})\b", re.IGNORECASE)),
    ("snils", re.compile(r"\b\d{3}-\d{3}-\d{3}\s*\d{2}\b")),
    ("passport", re.compile(r"\b(?:паспорт|пасп\.)\s*(?:серия\s*)?(\d{4})\s*(?:№\s*)?(\d{6})\b", re.IGNORECASE)),
    ("passport_num", re.compile(r"\b\d{4}\s+\d{6}\b")),
    ("account", re.compile(r"\b(?:сч\.?|счёт|расч[её]тный\s+счёт|лицевой\s+счёт)\s*:?\s*№?\s*(\d{20})\b", re.IGNORECASE)),
    ("account_bare", re.compile(r"\b\d{20}\b")),
    # р/с и к/с принято записывать группами по 4 цифры: «4070 2810 1432 4000 0055»
    ("account_grouped", re.compile(r"\b\d{4}(?:[ \u00a0]\d{4}){4}\b")),
    ("bik", re.compile(r"\bБИК\s*:?\s*(\d{9})\b", re.IGNORECASE)),
    ("phone", re.compile(r"(?:\+7|8)[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")),
    ("phone_local", re.compile(r"\(\d{3,4}\)[\s\-]?\d{3}[\s\-]?(?:\d{3}|\d{2}[\s\-]?\d{2}|\d{4})\b")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    # ссылки на веб-свойства сторон (в т.ч. домен заказчика в шаблоне договора)
    ("url", re.compile(r"https?://[^\s)\]»]+|www\.[A-Za-z0-9.-]+[^\s)\]»]*", re.IGNORECASE)),
    # «ИНН/КПП 1657043757/165701001» — целиком до реквизита «ИНН…КПП» идёт первая половина
    ("inn_slash", re.compile(r"\b\d{10}/\d{9}\b")),
    ("inn_bare", re.compile(r"\b(?:ИНН|ОГРН|КПП)\b[^\d]{0,10}(\d{9,15})")),
]

# Города: "г. Москва", "город Москва", "в г. Москве" (творительный падеж — упрощённо)
_TEL_LINE = re.compile(r"[^\n]*(?:тел\.?|факс|т/ф|тел/факс)[^\n]*", re.IGNORECASE)
_BARE_PHONE_TAIL = re.compile(r"(?<![\d\-])\d{3}-\d{3,4}(?![\d\-])")

_CITY_PREFIX = re.compile(
    r"\b(?:г\s*\.|город|гор\s*\.|в\s+г\s*\.|в\s+городе)\s*([А-ЯЁ][А-Яа-яЁё\- \n\u00a0]{1,40})",
    re.IGNORECASE,
)
# ---------- Денежные суммы (галочка «Денежные суммы») ----------
# Числительные с границей слова (род./дат./твор. падежи основных форм).
# Никаких открытых окончаний: «сто\w*» ловило «стороны», «стоимость» и т.п.
_RU_NUM = (
    r"(?:двадцатью|двадцати|двадцать|тридцати|тридцатью|тридцать"
    r"|одиннадцати|одиннадцатью|одиннадцать|двенадцати|двенадцатью|двенадцать"
    r"|тринадцати|тринадцатью|тринадцать|четырнадцати|четырнадцатью|четырнадцать"
    r"|пятнадцати|пятнадцатью|пятнадцать|шестнадцати|шестнадцатью|шестнадцать"
    r"|семнадцати|семнадцатью|семнадцать|восемнадцати|восемнадцатью|восемнадцать"
    r"|девятнадцати|девятнадцатью|девятнадцать"
    r"|пятьдесят|пятидесяти|пятьюдесятью|шестьдесят|шестидесяти|шестьюдесятью"
    r"|семьдесят|семидесяти|семьюдесятью|восемьдесят|восьмидесяти|восьмьюдесятью"
    r"|девяносто|девяноста|сорок|сорока"
    r"|четыреста|четырёхсот|четырехсот|четырёмстам|четыремстам|четырьмястами"
    r"|пятьсот|пятисот|пятистам|пятьюстами|шестьсот|шестисот|шестистам|шестьюстами"
    r"|семьсот|семисот|семистам|семьюстами|восемьсот|восьмисот|восьмистам|восьмьюстами"
    r"|девятьсот|девятисот|девятистам|девятьюстами|двести|двухсот|двумстам|двумястами"
    r"|триста|трёхсот|трехсот|трёмстам|тремстам|тремястами"
    r"|четырьмя|четырём|четырем|четырёх|четырех|четыре"
    r"|одиннадцатью|один|одна|одно|одного|одному|одном|одних|одними|одной|одну"
    r"|двумя|двум|двух|две|два"
    r"|тремя|трём|трем|трёх|трех|три"
    r"|пятью|пяти|пять|шестью|шести|шесть|семью|семи|семь"
    r"|восьмью|восьми|восемь|девятью|девяти|девять"
    r"|десятью|десяти|десять|ста|сто)"
)
_RU_SCALE = r"(?:тысячи|тысяча|тысячей|тысяч|миллион\w*|миллиард\w*|триллион\w*)"
_CURRENCY = r"(?:₽|рубли|рублей|рубля|рубль|руб\.?|копейки|копеек|копейка|коп\.?)"
# цифровые суммы: 32 611 975,59 / 7 174 634,63 / 1 000 000;
# одиночная группа «15 000» не считается деньгами без дробной части/валюты —
# иначе на чертежах выкрашиваются размерные цепочки
_MONEY_GROUPED = re.compile(
    r"\b(\d{1,3}(?:[ \u00a0]\d{3}){1,4}(?:[.,]\d{1,2})?)([ \u00a0]?" + _CURRENCY + r")?\b",
    re.IGNORECASE | re.UNICODE,
)


def _money_grouped_ok(m) -> bool:
    seg = m.group(1)
    groups = seg.count(" ") + seg.count("\u00a0")
    if groups >= 2:
        return True
    if re.search(r",\d{1,2}$", seg):   # дробная часть через запятую — РФ-формат денег
        return True
    return bool(m.group(2))
# сумма прописью: кандидатная последовательность из 2+ числительных;
# принимается только при наличии масштабного слова или денежного контекста рядом
_MONEY_WORDS_CAND = re.compile(
    r"\b" + _RU_NUM + r"(?:[\s\u00a0]+(?:" + _RU_NUM + r"|" + _RU_SCALE + r"))+",
    re.IGNORECASE | re.UNICODE,
)
_MONEY_CTX = re.compile(
    r"руб|коп|₽|сумм|стоимост|цен(?:а|е|у|ой|ы)\b|плат\w*|оплат\w*|ндс",
    re.IGNORECASE | re.UNICODE,
)
# мелочь рядом с валютой: «рублей 59 копеек», «59 копеек», «22 рубля»
_MONEY_SMALL = re.compile(
    r"\b\d{1,2}[\s\u00a0]*" + _CURRENCY + r"(?![\w])"
    r"|\b" + _CURRENCY + r"[\s\u00a0]+\d{1,2}\b",
    re.IGNORECASE | re.UNICODE,
)
_MONEY_SCALE_RE = re.compile(_RU_SCALE, re.IGNORECASE)


def _looks_like_money_words(text, m):
    seg = m.group(0)
    tail = text[m.end(): m.end() + 60]
    if _MONEY_SCALE_RE.search(seg):
        return True
    return bool(_MONEY_CTX.search(tail))


# Подписи. Каждое правило — (паттерн, проверка_внутреннего_текста):
# второй элемент True — содержимое между слэшами должно быть похоже на ФИО
# (иначе ловятся технические обозначения вида «ТК20-7/1 … ТК20-7/2»).
# «Подпись Дата» — заголовок колонки в штампе, а не подпись: не маскируем.
# Только слово-маркер подписи, без «съедания» следующих до 60 символов:
# конструкции «подписанный «Акт…»», «подписания договора», «подписи Сторон» —
# обычные обороты, данных не несут; длинный хвост выкрашивал целые пункты.
_SIGNATURE = [
    (re.compile(r"\bподпис(?:ано|ан|ана|аны)(?!\s*[дд]ат)\b", re.IGNORECASE), False),
    (re.compile(r"/\s*[А-ЯЁA-Z][^/\n]{1,60}\s*/"), True),
    (re.compile(r"_{3,}\s*(?:/[^\n]{0,40}/)?"), False),
    (re.compile(r"\bМ\.П\.\b"), False),
    (re.compile(r"\bподписал\w*\b", re.IGNORECASE), False),
]

# Электронная подпись: видимые реквизиты сертификата/штампа КЭП
_EP_STAMP = re.compile(
    r"(?:электронн\w+\s+подпис\w*|подписан\w*\s+[^\n]{0,80}"
    r"|сертификат\w*\s*:?[^\n]{0,70}"
    r"|серийн\w*\s+номер\w*[^\n]{0,50}"
    r"|кем\s+выдан\w*[^\n]{0,70}"
    r"|действител(?:ен|ьна)\s+до[^\n]{0,50}"
    r"|владелец\w*\s+сертификата[^\n]{0,70}"
    r"|ЭЦП[^\n]{0,50})",
    re.IGNORECASE,
)

# Улицы: "ул. Ленина", "улица Ленина, д. 5", "пр. Мира"
# Порядок важен: длинные формы первыми, иначе "ул" съест начало "улица".
_STREET = re.compile(
    r"\b(?i:улица|проспект|переулок|бульвар|набережная|площадь|шоссе|аллея|проезд|тупик|спуск|тракт|"
    r"микрорайон|посёлок|поселок|деревня|село|хутор|аул|кишлак|"
    r"ул\s*\.?|пр-т|пр\s*\.?|пер\s*\.?|бул\s*\.?|наб\s*\.?|пл\s*\.?|мкр\s*\.?|пос\s*\.?|дер\s*\.?|ш\s*\.?)"
    r"[\s\u00a0]*(?-i:[А-ЯЁA-Z][А-Яа-яЁёA-Za-z0-9\-]{1,60})"
    r"(?:[\s\u00a0]+(?:(?-i:[А-ЯЁA-Z][А-Яа-яЁёA-Za-z0-9\-]*)|(?i:(?:д|дом|кв|квартира|стр|корп|вл|владение))[\s\u00a0]*\.?[\s\u00a0]*\d{1,4})){0,3}"
    r"(?:[\s\u00a0]*,?[\s\u00a0]*(?:(?i:(?:д|дом|кв|квартира|стр|корп|вл|владение))[\s\u00a0]*\.?[\s\u00a0]*)?"
    r"\d{1,4}[\s\u00a0]?(?:(?-i:[А-Яа-я])(?![А-Яа-яA-Za-z0-9]))?(?:[\s\u00a0]?/[\s\u00a0]?\d{1,4}(?:(?-i:[А-Яа-я])(?![А-Яа-яA-Za-z0-9]))?)?)?",
    re.UNICODE,
)
# Инверсный порядок адреса: «Тэцовский проезд», «Каширское шоссе» —
# прилагательное-топоним перед типом дороги (казённые адреса Татарстана и др.)
_STREET_INV = re.compile(
    r"\b[А-ЯЁ][а-яё\-]{3,}\s+(?:[Пп]роезд|[Пп]роспект|[Тт]ракт|[Тт]упик|[Сс]пуск|[Аа]ллея|[Шш]оссе|[Бб]ульвар|[Пп]ереулок|[Мм]икрорайон)\b",
)
# Голый адрес без типа улицы: «по Примерной, 12а» (номер дома до 3 цифр, чтобы не ловить годы)
_STREET_PO = re.compile(
    r"\bпо[\s\u00a0]+[А-ЯЁ][а-яё]{2,}[\s\u00a0]*,?[\s\u00a0]*\d{1,3}[\s\u00a0]?[А-Яа-я]?(?:[\s\u00a0]?/[\s\u00a0]?\d{1,3}[А-Яа-я]?)?\b"
)
# Адрес «Улица, дом[литера]» без типа улицы: «Примерная, 60а», «Примерная,81а» (CAD)
_STREET_BARE = re.compile(
    r"\b[А-ЯЁ][а-яё]{2,}\s*,\s*\d{1,4}\s*[А-Яа-я]?\b"
)


def _is_stop(text: str) -> bool:
    low = text.strip().lower()
    if low in STOP_WORDS:
        return True
    # если все слова — стоп-слова
    words = re.findall(r"[а-яёa-z]+", low)
    if words and all(w in STOP_WORDS for w in words):
        return True
    return False


def _overlaps(a_start, a_end, entities):
    for e in entities:
        if not (a_end <= e.start or a_start >= e.end):
            return True
    return False


def detect_entities(text: str, enabled_types=None) -> list:
    """Найти все сущности в тексте. enabled_types — set типов или None (все)."""
    if enabled_types is None:
        enabled_types = {"fio", "org", "requisites", "city", "street", "signature", "money"}
    entities = []

    def add(m_text, typ, s, e, conf=1.0):
        m_text = m_text.strip()
        if len(m_text) < 2:
            return
        if _is_stop(m_text) and typ in ("fio", "city"):
            return
        if _overlaps(s, e, entities):
            return
        entities.append(Entity(m_text, typ, s, e, conf))

    # --- Реквизиты (самые точные, ставим первыми) ---
    if "requisites" in enabled_types:
        for name, pat in _REQUISITES:
            for m in pat.finditer(text):
                # для шаблонов с группами берём всё совпадение
                add(m.group(0), "requisites", m.start(), m.end(), 0.98)

    # Хвосты телефонов в «Тел/факс»-строках без кода города:
    # «Тел/факс: (8552) 219-359, 219-459» — вторая группа тоже часть номера
    if "requisites" in enabled_types:
        for m in _TEL_LINE.finditer(text):
            for bm in _BARE_PHONE_TAIL.finditer(m.group(0)):
                s = m.start() + bm.start()
                e = m.start() + bm.end()
                if _overlaps(s, e, entities):
                    continue
                add(text[s:e], "requisites", s, e, 0.85)

    # --- Денежные суммы (только по галочке) ---
    if "money" in enabled_types:
        for m in _MONEY_GROUPED.finditer(text):
            if not _money_grouped_ok(m):
                continue
            add(m.group(0), "money", m.start(), m.end(), 0.8)
        for m in _MONEY_WORDS_CAND.finditer(text):
            if not _looks_like_money_words(text, m):
                continue
            add(m.group(0), "money", m.start(), m.end(), 0.75)
        for m in _MONEY_SMALL.finditer(text):
            if _overlaps(m.start(), m.end(), entities):
                continue
            add(m.group(0), "money", m.start(), m.end(), 0.7)

    # --- Организации ---
    if "org" in enabled_types:
        _QUOTED_PATS = (_ORG_QUOTED, _ORG_CAPS_QUOTED, _ORG_QUOTED_ANYCASE)
        for pat in (_ORG_QUOTED, _ORG_WORD, _ORG_FILIAL, _ORG_CAPS_QUOTED, _ORG_CONTEXT, _ORG_QUOTED_ANYCASE, _ORG_UTILITY_NETWORKS, _ORG_ADJ_POWER):
            for m in pat.finditer(text):
                # Названия документов/нормативов в кавычках («Об утверждении
                # правил…», «Тепловые сети» к ГОСТ) — не организации: если
                # непосредственно перед кавычками стоит номер/ГОСТ/приказ —
                # пропускаем. «Филиал …», «членов …» — перед кавычками
                # стоит само слово-организация, оно под защиту не попадает.
                if pat in _QUOTED_PATS:
                    pre = text[max(0, m.start() - 60):m.start()]
                    if _DOC_QUOTE_CTX.search(pre):
                        continue
                    # роли/штампы в кавычках — не организации («Заказчик», «Автор»,
                    # «УТВЕРЖДАЮ», «СОГЛАСОВАНО»): вырезание их делает документ нечитаемым
                    inner = m.group(0).strip('«»"\' ').strip().lower().replace("ё", "е")
                    if inner in _QUOTED_ROLES:
                        continue
                m_text = m.group(0)
                m_end = m.end()
                # «Филиале Банка ВТБ (ПАО) в г. Нижнем Новгороде»:
                # «в г. …» — адрес, не часть названия — обрываем перед ним
                cut = re.search(r"\s+в\s+(?:г\.|гор\.|городе)(?![А-Яа-яЁёA-Za-z])", m_text)
                if cut:
                    m_text = m_text[:cut.start()].rstrip(" ,.-")
                    m_end = m.start() + cut.start()
                add(m_text, "org", m.start(), m_end, 0.95)

    # --- Подписи (+ электронная подпись КЭП, если включена галочка) ---
    if "signature" in enabled_types or "epk" in enabled_types:
        for pat, check_fio in _SIGNATURE:
            if pat is None:
                continue
            for m in pat.finditer(text):
                if check_fio and not _slash_inner_is_fio(m.group(0).strip("/ ").strip()):
                    continue
                add(m.group(0), "signature", m.start(), m.end(), 0.9)
    if "epk" in enabled_types:
        for m in _EP_STAMP.finditer(text):
            add(m.group(0), "epk", m.start(), m.end(), 0.9)

    # --- Улицы ---
    if "street" in enabled_types:
        for m in _STREET.finditer(text):
            add(m.group(0), "street", m.start(), m.end(), 0.92)
        for m in _STREET_INV.finditer(text):
            if _overlaps(m.start(), m.end(), entities):
                continue
            add(m.group(0), "street", m.start(), m.end(), 0.75)
        for m in _STREET_PO.finditer(text):
            if _overlaps(m.start(), m.end(), entities):
                continue
            add(m.group(0), "street", m.start(), m.end(), 0.85)
        for m in _STREET_BARE.finditer(text):
            if _overlaps(m.start(), m.end(), entities):
                continue
            add(m.group(0), "street", m.start(), m.end(), 0.7)

    # --- ФИО ---
    if "fio" in enabled_types:
        for m in _SURNAME_DATE.finditer(text):
            a, b = int(m.group(3)), int(m.group(4))
            # «Фамилия 06.25» (ММ.ГГ) или «Фамилия 22.04» (ДД.ММ): первый
            # номер — месяц или день, второй — год или месяц. Невалидная
            # пара (напр. 45.99) — техническая подпись, не дата подписи.
            if a > 31 or (a > 12 and b > 12):
                continue
            w1 = m.group(1).lower()
            if w1 in _SURNAME_GUARD or w1 in STOP_WORDS:
                continue
            add(m.group(0), "fio", m.start(), m.end(), 0.7)
        for m in _FIO_SLASH.finditer(text):
            inner = m.group(0).strip("/ ").strip()
            if len(inner) >= 4 and not _is_stop(inner) and _slash_inner_is_fio(inner):
                add(m.group(0), "fio", m.start(), m.end(), 0.9)
        for m in _FIO_INIT.finditer(text):
            t = m.group(0).strip()
            # «М.П.» — место печати, не инициалы: «М.П. Генеральный» — это
            # печать + роль, а не ФИО.
            if re.match(r"^М\.\s*П\.", t):
                continue
            # «З.З. Ду300» — шифр изделия, а не инициалы: не трогаем коды,
            # где после инициалов сразу идёт цифра.
            if m.end() < len(text) and text[m.end()].isdigit():
                continue
            # «А.Л. Генеральный» — инициалы + слово-функция вместо фамилии:
            # отбрасываем, только если ПОСЛЕДНЕЕ слово самого кандидата —
            # должность. Раньше смотрели и на текст ПОСЛЕ кандидата, и из-за
            # переноса роли на новую строку («А.А. Мавлитов» в графе подписи,
            # а «директора - директор» строкой ниже) настоящее ФИО вместе со
            # словом-должностью после него отбрасывалось и оставалось в файле.
            last_word = re.search(r"[А-ЯЁа-яё]+$", t)
            if last_word and re.match(
                r"^(?:генеральн\w*|директор\w*|начальник\w*|главн\w*|ведущ\w*|"
                r"исполн\w*|руководител\w*|заместител\w*|президент\w*|управля\w*)$",
                last_word.group(0), re.IGNORECASE,
            ):
                continue
            if not _is_stop(t):
                add(t, "fio", m.start(), m.end(), 0.88)
        for m in _FIO_FULL.finditer(text):
            # обрезаем стоп-слова по краям (напр. «Директор», «Согласовано»)
            words = list(re.finditer(r"[А-ЯЁа-яё]+", m.group(0)))
            if not words:
                continue
            left = 0
            right = len(words) - 1
            while left <= right and words[left].group(0).lower() in STOP_WORDS:
                left += 1
            while right >= left and words[right].group(0).lower() in STOP_WORDS:
                right -= 1
            trimmed = left > 0 or right < len(words) - 1
            if left > right:
                continue
            if right - left + 1 < 2 and not trimmed:
                continue
            s = m.start() + words[left].start()
            e = m.start() + words[right].end()
            if _overlaps(s, e, entities):
                continue
            t = text[s:e].strip()
            if _is_stop(t):
                continue
            words_list = t.split()
            if len(words_list) < 1:
                continue
            # «это действительно ФИО»: отчество или фамилия с типичным окончанием
            if not _looks_like_fio(words_list):
                continue
            if len(words_list) == 1:
                # Одиночное слово — только если это ФИО после вырезанной роли:
                # «Коровкин⏎Нач» → «Коровкин», «Проверил⏎Охотин» → «Охотин».
                # «Нет⏎Управление» (оба слова — не ФИО) не трогаем; короткие
                # слова («Нет», «Все») — тоже.
                if not trimmed or len(words_list[0]) < 4:
                    continue
            add(t, "fio", s, e, 0.8)
        # Разряженные инициалы CAD: «Д .Г .» / «Д . Г.»
        for m in _SPACED_INITIALS.finditer(text):
            t = m.group(0).strip()
            # Инициалы пишутся с точками: «Д .Г .», «И . И .». «Э .  В» без
            # точки и «Ц .П .065» (сразу цифра) — не ФИО, а обозначения.
            if len(t) >= 3 and t.endswith("."):
                if m.end() < len(text) and text[m.end()].isdigit():
                    continue
                add(t, "fio", m.start(), m.end(), 0.75)
        # Фамилия отдельной строкой в блоке подписи (раскладка pdfminer):
        # «… Лист №док ПодписьДата \n Савельева \n 06.25 …». Требуем маркер
        # должности неподалёку и дату подписи с одной из сторон — без этого
        # правило может принять за фамилию обычное слово из текста.
        for m in _STAMP_SURNAME.finditer(text):
            w0 = m.group(1)
            low = w0.lower()
            if low in STOP_WORDS or low in _SURNAME_GUARD:
                continue
            if _MARKER_WORD.fullmatch(w0):
                continue
            before = text[max(0, m.start() - 300):m.start()]
            after = text[m.end():m.end() + 300]
            if not _MARKER_WORD.search(before) or "Подпись" not in before:
                continue
            if not (_STAMP_DATE.search(before) or _STAMP_DATE.search(after)):
                continue
            s_m, e_m = m.start(1), m.end(1)
            if _overlaps(s_m, e_m, entities):
                continue
            add(w0, "fio", s_m, e_m, 0.8)
        # Фамилия рядом со словом-маркером должности (та же строка, ±2 слова):
        # «Фамилия ГИП», «Разраб. Фамилия», «ГИП Фамилия»
        _WIN = 40     # окно поиска слова (символов)
        _START = 15   # слово должно начинаться/заканчиваться в пределах 15 символов от маркера
        for mk in _MARKER_WORD.finditer(text):
            before_start = max(0, mk.start() - _WIN)
            before = text[before_start: mk.start()]
            after = text[mk.end(): mk.end() + _WIN]
            cand = []
            bl = list(_CAP_WORD.finditer(before))
            bl = [m for m in bl if m.end() >= len(before) - _START]
            if bl:
                m_last = bl[-1]
                cand.append((m_last.group(0), before_start + m_last.start()))
            ar = list(_CAP_WORD.finditer(after))
            ar = [m for m in ar if m.start() <= _START]
            if ar:
                m_first = ar[0]
                cand.append((m_first.group(0), mk.end() + m_first.start()))
            for w, off in cand:
                low = w.lower()
                if low in STOP_WORDS or low in _SURNAME_GUARD:
                    continue
                if _MARKER_WORD.fullmatch(w):
                    continue
                add(w, "fio", off, off + len(w), 0.72)
        # Должность-маркер (Разраб./Проверил/ГИП/…) + голые инициалы — только инициалы,
        # которые не покрылись полными ФИО-правилами (напр. «Главный инж.: … А.Б»)
        for mk in _TITLE_MARKER.finditer(text):
            window = text[mk.end(): mk.end() + 80]
            # только в пределах той же строки
            nl = window.find("\n")
            if nl != -1:
                window = window[:nl]
            base = mk.end()
            for im in _INITIALS.finditer(window):
                s_i = base + im.start()
                e_i = base + im.end()
                if _overlaps(s_i, e_i, entities):
                    continue
                add(im.group(0), "fio", s_i, e_i, 0.78)

    # --- Города ---
    if "city" in enabled_types:
        for m in _CITY_PREFIX.finditer(text):
            raw = m.group(1)
            # город может оборваться на стоп-слове: «Нижнекамске Республики
            # Татарстан ⏎ Стадия ⏎ Лист» — «Стадия» к нему не относится.
            keep_end = 0
            for wm in re.finditer(r"[А-ЯЁа-яё][А-Яа-яЁё\-]*", raw):
                if len(wm.group(0)) < 2 or wm.group(0).lower() in STOP_WORDS:
                    break
                keep_end = wm.end()
            city = raw[:keep_end].strip()
            # обрезаем хвост после запятой/точки
            city = re.split(r"[,;.]", city)[0].strip()
            if len(city) >= 3 and not _is_stop(city):
                add(city, "city", m.start(1), m.start(1) + len(re.split(r"[,;.]", raw[:keep_end])[0].rstrip()), 0.9)
        # города по словарю (без префикса) — со склонением по основе слова
        # (именительный и падежные формы городов и областей)
        for pat in _city_patterns():
            for m in pat.finditer(text):
                # не дублировать, если уже найден с префиксом
                if _overlaps(m.start(), m.end(), entities):
                    continue
                add(m.group(0), "city", m.start(), m.end(), 0.75)

    # --- «Филиал» перед названием организации — тоже часть названия ---
    # «директора Филиала АО «Татэнерго»»: слово «Филиала» непосредственно
    # предшествует названию — его тоже закрываем.
    for e in entities:
        if e.type != "org":
            continue
        pre = text[max(0, e.start - 40):e.start]
        m = _FILIAL_BACK.search(pre)
        if not m:
            continue
        new_start = max(0, e.start - 40) + m.start()
        clash = False
        for o in entities:
            if o is e:
                continue
            if not (new_start >= o.end or e.start <= o.start):
                clash = True
                break
        if clash:
            continue
        e.start = new_start
        e.text = text[e.start:e.end].strip()

    # --- Расширение организации на следующие строки КАПСОМ (фирменный блок под логотипом) ---
    extended = set()
    for e in entities:
        if e.type != "org":
            continue
        rest = text[e.end:e.end + 140]
        m = _ORG_EXT.match(rest)
        if not m:
            continue
        seg = m.group(0)
        lines = [l for l in seg.split("\n") if l.strip()]
        if any(_STD_LINE.match(l.strip()) for l in lines):
            continue
        new_end = e.end + len(seg)
        # не задевать другие сущности
        if any(not (new_end <= o.start or e.end >= o.end)
               for o in entities if o is not e and o.start < new_end and o.end > e.end):
            continue
        e.end = new_end
        e.text = text[e.start:e.end].strip()
        extended.add(id(e))

    # --- То же для текста без переносов строк (pypdfium2 не вставляет \n):
    # продлеваем org-сущность на следующие токены ВЕСЬ КАПС (фирменный блок
    # под логотипом — заголовок КАПСОМ в шапке документа и т.п.)
    for e in entities:
        if e.type != "org" or id(e) in extended:
            continue
        pos = e.end
        absorbed = 0
        new_end = e.end
        for _ in range(8):
            m_ws = _WS_ONLY.match(text, pos)
            pos = m_ws.end()
            m = _TOK.match(text, pos)
            if not m:
                break
            tok = m.group(0)
            letters = [c for c in tok if c.isalpha()]
            all_caps = bool(letters) and all(c.isupper() for c in letters) and len(letters) >= 2
            if not all_caps:
                break
            if absorbed + (m.end() - new_end) > 60:
                break
            pos = m.end()
            absorbed = pos - e.end
            new_end = pos
        if new_end == e.end:
            continue
        # обрезаем хвостовые пробелы
        seg = text[e.end:new_end]
        lines = [l for l in seg.split("\n") if l.strip()]
        if any(_STD_LINE.match(l.strip()) for l in lines):
            continue
        if any(not (new_end <= o.start or e.end >= o.end)
               for o in entities if o is not e and o.start < new_end and o.end > e.end):
            continue
        e.end = new_end
        e.text = text[e.start:e.end].strip()

    # --- Голые топонимы: стержни уже найденных улиц/городов встречаются
    # в чертёжных надписях без префикса («Корабельная 40» в штампе-выноске).
    # Берём первое слово города и слова улицы без типового слова-дороги;
    # длина ≥ 7 — чтобы не задевать «Мира», «Ленина» и т.п.
    _STREET_TYPE_WORDS = {
        "улица", "проспект", "переулок", "бульвар", "набережная", "площадь",
        "шоссе", "аллея", "проезд", "тупик", "спуск", "тракт", "микрорайон",
        "посёлок", "поселок", "деревня", "село", "хутор", "аул", "кишлак",
        "ул", "пр", "пер", "бул", "наб", "пл", "мкр", "пос", "дер", "ш",
    }
    stems = []
    for e in entities:
        words = re.findall(r"[А-ЯЁ][А-Яа-яЁё\-]{6,}", e.text)
        if e.type == "street":
            for w in words:
                lw = w.lower()
                if lw in STOP_WORDS or lw in _STREET_TYPE_WORDS:
                    continue
                stems.append(w)
        elif e.type == "city":
            if words:
                w = words[0]
                if w.lower() not in STOP_WORDS:
                    stems.append(w)
    seen = set()
    for w in stems:
        low = w.lower()
        if low in seen:
            continue
        seen.add(low)
        base = w[:-2] if len(w) >= 9 else w
        try:
            pat = re.compile(re.escape(base) + r"[а-яё\-]{0,4}\b", re.IGNORECASE)
        except Exception:
            continue
        for m in pat.finditer(text):
            add(m.group(0), "street", m.start(), m.end(), 0.7)

    entities.sort(key=lambda e: e.start)
    return entities


def summarize(entities) -> dict:
    """Статистика по типам."""
    out = {}
    for e in entities:
        out[e.type] = out.get(e.type, 0) + 1
    return out
