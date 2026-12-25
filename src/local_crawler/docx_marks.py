"""The marks a Word document shows without storing them as text: list numbers (ECMA-376 17.18.59) and symbol fonts."""

from __future__ import annotations

import re
from dataclasses import dataclass

_ROMAN = ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
          (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"))
# One sign for each number, from 1.
_SIGNS = {
    "ganada": "가나다라마바사아자차카타파하",
    "chosung": "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ",
    "decimalEnclosedCircle": "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳",
    "decimalEnclosedFullstop": "⒈⒉⒊⒋⒌⒍⒎⒏⒐⒑⒒⒓⒔⒕⒖⒗⒘⒙⒚⒛",
    "decimalEnclosedParen": "⑴⑵⑶⑷⑸⑹⑺⑻⑼⑽⑾⑿⒀⒁⒂⒃⒄⒅⒆⒇",
    "ideographEnclosedCircle": "㊀㊁㊂㊃㊄㊅㊆㊇㊈㊉",
    "ideographTraditional": "甲乙丙丁戊己庚辛壬癸",
    "ideographZodiac": "子丑寅卯辰巳午未申酉戌亥",
    "aiueo": "ｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾅﾆﾇﾈﾉﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾖﾗﾘﾙﾚﾛﾜｦﾝ",
    "aiueoFullWidth": "アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲン",
    "irohaFullWidth": "イロハニホヘトチリヌルヲワカヨタレソツネナラムウヰノオクヤマケフコエテアサキユメミシヱヒモセスン",
    "russianLower": "абвгдежзиклмнопрстуфхцчшщыэюя",
}
_SIGNS["decimalEnclosedCircleChinese"] = _SIGNS["decimalEnclosedCircle"]
_SIGNS["russianUpper"] = _SIGNS["russianLower"].upper()
# Digits written one after the other, from 0.
_DIGITS = {
    "koreanDigital": "영일이삼사오육칠팔구", "koreanDigital2": "零一二三四五六七八九",
    "ideographDigital": "〇一二三四五六七八九", "japaneseDigitalTenThousand": "〇一二三四五六七八九",
    "taiwaneseDigital": "○一二三四五六七八九", "decimalFullWidth": "０１２３４５６７８９",
    "decimalFullWidth2": "０１２３４５６７８９", "hindiNumbers": "०१२३४५६७८९", "thaiNumbers": "๐๑๒๓๔๕๖๗๘๙",
}
# Digits with a sign for ten; the numbers beyond 99 differ between these systems and are not confirmed.
_COUNTING = {
    "koreanCounting": "일이삼사오육칠팔구십", "japaneseCounting": "一二三四五六七八九十",
    "chineseCounting": "一二三四五六七八九十", "chineseCountingThousand": "一二三四五六七八九十",
    "taiwaneseCounting": "一二三四五六七八九十", "taiwaneseCountingThousand": "一二三四五六七八九十",
}
_LEGAL = {"ideographLegalTraditional": "壹貳參肆伍陸柒捌玖拾", "chineseLegalSimplified": "壹贰叁肆伍陆柒捌玖拾",
          "japaneseLegal": "壱弐参四伍六七八九拾"}
_KOREAN_ONES = " 하나 둘 셋 넷 다섯 여섯 일곱 여덟 아홉".split(" ")
_KOREAN_TENS = " 열 스물 서른 마흔 쉰 예순 일흔 여든 아흔".split(" ")
# The marks of ordinary bulleted lists, which a Markdown "-" stands for. Any other bullet is part of what is written.
_PLAIN_BULLETS = frozenset("•·∙●▪◾-–—‧⦁")


def format_number(number: int, name: str, custom: str = "") -> tuple[str, bool]:
    """One list number in a format, and whether that is certainly what Word shows. If not, it stays a plain number."""
    if name == "none":
        return "", True
    if name == "custom":        # "01, 02, 03, ..." or "001, 002, ..."
        zeros = re.match(r"0*1(?=,|$)", custom)
        return (str(number).zfill(len(zeros[0])), True) if zeros else (str(number), False)
    if name in {"decimal", "decimalHalfWidth", "bullet"}:
        return str(number), True
    if name == "decimalZero":
        return str(number).zfill(2), True
    if name == "numberInDash":
        return f"- {number} -", True
    if name == "hex":
        return f"{number:X}", True
    if name in _DIGITS:
        return "".join(_DIGITS[name][int(digit)] for digit in str(number)), True
    if number < 1:
        return str(number), number == 0 and name in {"upperRoman", "lowerRoman", "ordinal"}
    if name == "ordinal":
        ending = "th" if number % 100 in {11, 12, 13} else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
        return f"{number}{ending}", True
    if name in {"lowerRoman", "upperRoman"} and number < 4000:
        text, rest = "", number
        for value, sign in _ROMAN:
            text, rest = text + sign * (rest // value), rest % value
        return text if name == "lowerRoman" else text.upper(), True
    if name in {"lowerLetter", "upperLetter"} and number <= 780:
        text = chr(ord("a") + (number - 1) % 26) * ((number - 1) // 26 + 1)
        return text if name == "lowerLetter" else text.upper(), True
    if name in _SIGNS and number <= len(_SIGNS[name]):
        return _SIGNS[name][number - 1], True
    if name == "ganada" and number <= 28:       # official Korean documents go on with 거, 너, 더 after 하
        return chr(ord(_SIGNS[name][number - 15]) + 4 * 28), False
    if name in _COUNTING and number < 100 or name in _LEGAL and number <= 10:
        signs = _COUNTING.get(name) or _LEGAL[name]
        tens, ones = divmod(number, 10)
        return ((signs[tens - 1] if tens > 1 else "") + (signs[9] if tens else "")
                + (signs[ones - 1] if ones else "")), True
    if name == "koreanLegal" and number < 100:
        return _KOREAN_TENS[number // 10] + _KOREAN_ONES[number % 10], True
    return str(number), False


@dataclass(frozen=True, slots=True)
class Level:
    """One level of a list definition."""

    start: int = 0
    format: str = "decimal"
    custom: str = ""
    text: str = ""            # "%1.%2": a place for the number of each level
    glue: str = " "           # what separates the mark from the text
    legal: bool = False       # all numbers as plain digits
    restart: int = 0          # starts again after a paragraph of any level below this one
    style: str = ""           # the paragraph style that stands for this level
    hidden: bool = False
    font: str = ""

    def bullet(self) -> str:
        text = "".join(symbol_text(char, self.font) or char for char in self.text).strip()
        # "o" in Courier New is Word's own second bullet; a private code without a known font has no readable sign.
        if (not text or text in _PLAIN_BULLETS or text == "o" and "courier" in self.font.lower()
                or any(0xE000 <= ord(char) < 0xF900 for char in text)):
            return "-"
        return text


def _table(first: int, signs: str) -> dict[int, str]:
    return {first + at: sign for at, sign in enumerate(signs) if sign != "\0"}


# Symbol fonts have pictures at the codes of ordinary letters. "\0" is a sign without a certain Unicode character.
_SYMBOL = {
    **_table(0x20, " !∀#∃%&∋()∗+,−./0123456789:;<=>?≅ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ[∴]⊥_\0αβχδεφγηιϕκλμνοπθρστυϖωξψζ{|}∼"),
    **_table(0xA0, "€ϒ′≤⁄∞ƒ♣♦♥♠↔←↑→↓°±″≥×∝∂•÷≠≡≈…\0\0↵ℵℑℜ℘⊗⊕∅∩∪⊃⊇⊄⊂⊆∈∉∠∇®©™∏√⋅¬∧∨⇔⇐⇑⇒⇓"
                   "◊〈®©™∑⎛⎜⎝⎡⎢⎣⎧⎨⎩⎪\0〉∫⌠⎮⌡⎞⎟⎠⎤⎥⎦⎫⎬⎭"),
}
_WINGDINGS = {
    **_table(0x20, " 🖉✂✁👓🕭🕮🕯🕿✆🖂🖃📪📫📬📭🗀🗁🗎🗏🗐🗄⌛🖮🖰🖲🖳🖴🖫🖬✇✍🖎✌👌👍👎☜☞☝☟🖐☺😐☹💣☠🏳🏱✈☼💧❄🕆✞🕈✠✡☪"
                   "☯ॐ☸♈♉♊♋♌♍♎♏♐♑♒♓🙰🙵●❍■□\0❑❒⬧⧫◆❖⬥⌧⮹⌘🏵🏶🙶🙷"),
    **_table(0x80, "⓪①②③④⑤⑥⑦⑧⑨⑩⓿❶❷❸❹❺❻❼❽❾❿🙢🙠🙡🙣🙞🙜🙝🙟·•⬝⭘\0\0\0\0❍▪◻\0\0★\0\0\0\0\0⌖\0\0\0✪✰"
                   "🕐🕑🕒🕓🕔🕕🕖🕗🕘🕙🕚🕛\0\0\0\0\0\0\0\0🙪🙫🙕🙔🙗🙖🙐🙑🙒🙓⌫⌦⮘➢⮙⮛⮈⮊⮉⮋←→↑↓↖↗↙↘🡸➔🡹🡻🡼🡽🡿🡾"
                   "⇦⇨⇧⇩⬄⇳⬁⬀⬃⬂\0\0✘✔☒☑"),
}
_WINGDINGS_2 = {0x4F: "✘", 0x50: "✔", 0x51: "☒", 0x52: "☑", 0x53: "☒", 0x54: "☒", 0xA3: "□",
                **_table(0x69, "⓪①②③④⑤⑥⑦⑧⑨⑩⓿❶❷❸❹❺❻❼❽❾❿")}
_WEBDINGS = {0x61: "✔", 0x63: "☐", 0x72: "✘"}
_FONTS = {"symbol": _SYMBOL, "wingdings": _WINGDINGS, "wingdings 2": _WINGDINGS_2, "webdings": _WEBDINGS,
          "wingdings 3": {}}


def symbol_text(text: str, font: str) -> str:
    """What a symbol font shows for `text`; a code without a known sign stays the private code it is stored as."""
    signs = _FONTS.get(font.strip().lower())
    if signs is None:
        return text
    shown = []
    for char in text:
        code = ord(char) - 0xF000 if 0xF020 <= ord(char) <= 0xF0FF else ord(char)
        shown.append(char if code > 0xFF or char.isspace() else signs.get(code) or chr(0xF000 + code))
    return "".join(shown)
