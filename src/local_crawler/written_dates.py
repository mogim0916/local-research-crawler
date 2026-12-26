"""Dates as pages write them, in figures or with the name of the month in about twenty languages."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

# January to December, folded: full names, the forms after a day, and abbreviations. From the Unicode CLDR.
_NAMES = (
    "djan djanuari ene enero gen gener gennaio ian ianuarie jan janeiro januar januari january január januára "
    "janv janvier jänner led leden ledna lednu oca ocak sty styczen styczeń stycznia styczniu tammi tammik "
    "tammikuu tammikuussa tammikuuta січ січень січня янв январь января",
    "feb febbraio feber febr febrer febrero februar februari februarie february február februára fev fevereiro "
    "fév févr février helmi helmik helmikuu helmikuussa helmikuuta lut lutego luty lutym peb pebruari úno únor "
    "února únoru únr şub şubat лют лютий лютого фев февр февраль февраля",
    "bře březen března březnu iii maalis maalisk maaliskuu maaliskuussa maaliskuuta maart mar marca march marcu "
    "marec maret mars mart martie marts marzec marzo març março mrt mrz már márc március mär märz бер берез "
    "березень березня мар март марта",
    "abr abril apr april aprile aprilie apríl apríla avr avril dub duben dubna dubnu huhti huhtik huhtikuu "
    "huhtikuussa huhtikuuta kwi kwie kwiecien kwiecień kwietnia kwietniu nis nisan ápr április апр апрель апреля "
    "кві квіт квітень квітня",
    "kvě květen května květnu mag maggio mai maig maio maj maja maju may mayo mayıs mei máj mája május touko "
    "toukok toukokuu toukokuussa toukokuuta май мая тра трав травень травня",
    "cze czerwca czerwcu czerwiec djuni giu giugno haz haziran iun iunie juin jun june junho juni junio juny jún "
    "júna június kesä kesäk kesäkuu kesäkuussa kesäkuuta čer červen června červnu čvn июн июнь июня чер черв "
    "червень червня",
    "djuli heinä heinäk heinäkuu heinäkuussa heinäkuuta iul iulie juil juillet jul julho juli julio juliol july "
    "júl júla július lip lipca lipcu lipiec lug luglio tem temmuz vii července červenci červenec črc črv čvc июл "
    "июль июля лип липень липня",
    "ago agost agosto agt agu agustus aoû août aug august augusta augusti augustus augusztus ağu ağustos elo elok "
    "elokuu elokuussa elokuuta sie sierpien sierpień sierpnia sierpniu srp srpen srpna srpnu viii авг август "
    "августа сер серп серпень серпня",
    "eyl eylül sep sept september septembra septembre septembrie septembro septiembre set setembre setembro "
    "setiembre settembre syys syysk syyskuu syyskuussa syyskuuta szept szeptember wrz wrzesien wrzesień wrzesnia "
    "wrzesniu września wrześniu zář září вер верес вересень вересня сен сент сентябрь сентября",
    "eki ekim loka lokak lokakuu lokakuussa lokakuuta oct october octobre octombrie octubre okt oktober október "
    "októbra ott ottobre out outubro paz pazdziernik pazdziernika pazdzierniku paź październik października "
    "październiku říj říjen října říjnu жов жовт жовтень жовтня окт октябрь октября",
    "kas kasım lis listopad listopada listopadu listopadzie marras marrask marraskuu marraskuussa marraskuuta "
    "noiem noiembrie nop nopember nov november novembra novembre novembro noviembre лис лист листоп листопад "
    "листопада ноя нояб ноябрь ноября",
    "ara aralık dec december decembra decembrie des desember desembre dez dezember dezembro dic dicembre "
    "diciembre déc décembre gru grudnia grudniu grudzien grudzień joulu jouluk joulukuu joulukuussa joulukuuta "
    "pro prosince prosinci prosinec xii гру груд грудень грудня дек декабрь декабря",
)
_MONTHS = {name: month for month, names in enumerate(_NAMES, 1) for name in names.split()}
_DIGIT = re.compile(r"\d")
_FIGURES = re.compile(r"(?<![\d.])(?:(\d{4})\s*[-./년年]\s*)?(\d{1,2})\s*([-./월月])\s*(\d{1,2})"
                      r"(?:\s*[-./]\s*(\d{4}|\d{2}(?!\s*[-./]\s*\d)))?(?!\d)")
_DAY_MONTH = re.compile(r"(?<![\d.,])(\d{1,2})(?:st|nd|rd|th|er|[oa.])?[\s-]+(?:de |of |d')?([^\W\d_]{3,12})(?![^\W\d_])\.?"
                        r"(?:,?[\s-]+(?:de |del |of )?(\d{4})(?!\d))?")
_MONTH_DAY = re.compile(r"(?:(?<!\d)(\d{4})\.?,?\s+)?(?<![^\W\d_])([^\W\d_]{3,12})\.?\s+(\d{1,2})(?:st|nd|rd|th|\.)?(?![\d:])"
                        r"(?:,?\s+(\d{4})(?!\d))?")
_EAST_ASIAN = re.compile("[가-힣\u3040-\u30ff\u4e00-\u9fff]")
_YEAR_FIRST = {"ko", "ja", "zh", "hu", "lt", "mn"}
_BOTH_WAYS = {"", "en", "en-us", "en-ca", "en-ph", "fil", "es-us"}


class Written(NamedTuple):
    year: int                   # 0 where the page leaves it out
    month: int
    day: int
    ambiguous: bool             # day and month could also be the other way round
    start: int
    end: int


def order_of(text: str, language: str) -> str:
    """The order of figures: "ymd", "dmy", or "" where a date can be meant either way. The script tells more than the
    page's `lang`, which templates leave at "en"."""
    sample = text[:20_000]
    if 10 * len(_EAST_ASIAN.findall(sample)) > len(sample):
        return "ymd"
    name = language.lower().replace("_", "-")
    if name in _BOTH_WAYS:
        return ""
    return "ymd" if name.partition("-")[0] in _YEAR_FIRST else "dmy"


def dates_in(text: str, order: str = "") -> Iterator[Written]:
    """Expects folded text."""
    if not _DIGIT.search(text):
        return
    for m in _FIGURES.finditer(text):
        first, a, sep, b, last = m.groups()
        month, day, year, ambiguous = int(a), int(b), int(first or 0), False
        if not first and last and len(last) == 2 and sep not in "월月":
            # 26.03.04 in Korea, 04.03.26 in Germany, 03/04/26 in America: known only with the order
            if order == "ymd":
                year, month, day = 2000 + int(a), int(b), int(last)
            else:
                year, month, day = 2000 + int(last), int(b), int(a)
                ambiguous = not order and month <= 12 and day <= 12 and month != day
                if month > 12:
                    month, day = day, month
        elif last and sep not in "월月":
            year = int(last)
            if sep == "." or order == "dmy":        # with dots the day comes first wherever the year is last
                month, day = day, month
            elif month > 12:
                month, day = day, month
            else:
                ambiguous = month != day and day <= 12
        elif not first and sep not in "월月":
            if month > 12 or order == "dmy" and day <= 12:
                month, day = day, month
            else:
                ambiguous = not order and month != day and day <= 12
        yield Written(year, month, day, ambiguous, m.start(), m.end())
    for m in _DAY_MONTH.finditer(text):
        if month := _MONTHS.get(m[2]):
            yield Written(int(m[3] or 0), month, int(m[1]), False, m.start(), m.end())
    for m in _MONTH_DAY.finditer(text):
        if month := _MONTHS.get(m[2]):
            yield Written(int(m[1] or m[4] or 0), month, int(m[3]), False, m.start(), m.end())
