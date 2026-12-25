"""Pages with known text for the OCR tests and measurements, drawn with the fonts of this computer."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import random

FONTS = {"malgun": ("malgun.ttf", 0), "batang": ("batang.ttc", 0), "dotum": ("gulim.ttc", 2),
         "hamchorom": ("HANBatang.ttf", 0)}
_FOLDER = Path("C:/Windows/Fonts")

KOREAN = """국가는 균형 있는 국민경제의 성장 및 안정과 적정한 소득의 분배를 유지하여야 한다.
이 조례는 주민의 복리 증진과 지역사회의 발전에 이바지함을 목적으로 한다.
위원장은 회의를 소집하고 그 의장이 되며, 부위원장은 위원장을 보좌한다.
피고는 원고에게 손해배상금과 이에 대한 지연이자를 지급할 의무가 있다고 봄이 타당하다.
신청서는 접수일부터 십사 일 이내에 검토를 마치고 그 결과를 서면으로 알려야 한다.
바람이 세게 불던 그날 밤, 할머니는 부엌에서 콩을 삶으며 옛이야기를 들려주셨다.
연구진은 시료를 세 번 되풀이하여 측정했으나 뚜렷한 차이를 확인하지 못하였다.
교통이 불편한 산간 마을에는 주마다 한 차례씩 이동 진료 차량이 찾아간다.
법원은 제출된 증거만으로는 공소사실을 인정하기에 부족하다고 판단하였다.
학생들은 쉬는 시간마다 운동장으로 뛰어나가 줄넘기와 공놀이를 즐겼습니다.
전시관의 관람 시간은 계절에 따라 달라질 수 있으므로 미리 확인하시기 바랍니다.
하천의 수질을 개선하기 위하여 오염물질 배출 시설에 대한 점검을 강화하기로 했다.
옆집 아저씨는 해마다 가을이면 잘 익은 감을 바구니에 담아 이웃과 나누었다.
예산안은 상임위원회의 예비심사를 거쳐 예산결산특별위원회에 회부된다.
기록물은 훼손되거나 없어지지 않도록 온도와 습도를 알맞게 유지하여 보존한다.
그는 끝내 아무 말도 하지 않은 채 창밖의 눈 덮인 들판만 바라보고 있었다.
사업자는 계약을 체결하기 전에 중요한 내용을 소비자가 이해하도록 설명하여야 한다.
깊은 숲속 옹달샘에는 새벽마다 노루와 꿩이 물을 마시러 내려온다고 합니다.
출석한 위원 과반수의 찬성으로 의결하되, 찬반이 같으면 부결된 것으로 본다.
농촌의 빈집을 고쳐 청년에게 빌려주는 사업이 올해 처음으로 시작되었다.
짧은 기간에 많은 비가 내려 저지대의 주택과 상가가 물에 잠기는 피해를 입었다.
도서관은 누구나 자유롭게 이용할 수 있으며 빌린 책은 정해진 날까지 돌려주어야 한다.
관계 기관의 장은 정당한 사유가 없으면 자료 제출 요구에 따라야 한다.
왜 그렇게 급히 떠났느냐고 묻자 그는 멋쩍게 웃으며 뒷머리를 긁적였다.""".splitlines()
ENGLISH = """The committee shall publish its findings within thirty days of the final hearing.
Water samples were collected at five stations along the river and stored in the dark.
No significant difference was found between the two groups after adjustment for age.
She opened the window, looked across the quiet harbour and began to read the letter.
Applicants must submit a signed copy of the form together with proof of residence.
The museum was rebuilt after the fire and reopened to visitors the following spring.
Further research is needed to determine whether the effect persists over time.
A quick inspection of the engine showed that the valve had not been closed properly.
Members of the public may attend the meeting but may not take part in the vote.
The author argues that trade, not conquest, explains the spread of the alphabet.
Each question should be answered on a separate sheet of paper, using black ink.
Low pressure over the northern sea will bring heavy rain and strong winds tonight.""".splitlines()
MIXED = """2024년 3월 15일(금) 오후 2시 30분부터 본관 4층 대회의실에서 회의를 개최한다.
총사업비는 1,234,500원이며 이 중 국비가 67.8%, 지방비가 32.2%를 차지한다.
문의: 기획조정과 담당자 (전화 02-1234-5678, 전자우편 help@example.org)
제12조제3항에 따라 과태료 500,000원 이하를 부과할 수 있다.
GDP 대비 R&D 투자 비율은 4.93%로 OECD 회원국 가운데 2위를 기록하였다.
측정 결과 평균은 25.4 kg, 표준편차는 3.07 kg이었다(n = 128, p < 0.05).
COVID-19 확진자는 전주보다 1,027명 줄어든 8,956명으로 집계되었다.
접수 기간은 2023. 11. 6.부터 2023. 12. 29.까지이며 기한을 넘기면 접수하지 않는다.
해당 지역의 인구는 48,391명이고 가구 수는 21,760가구이다.
PDF 파일은 10MB 이하로 첨부하고 파일 이름에 사업명을 적어 주십시오.""".splitlines()
HANJA = """대한민국(大韓民國)의 주권은 국민에게 있고 모든 권력은 국민으로부터 나온다.
「민법」 제750조 및 「국가배상법」 제2조제1항에 따른 손해배상을 청구하였다.
원고(原告)는 이 사건 토지(土地)를 1978. 5. 2. 매수(買受)하였다고 주장한다.
○ 추진 배경: 지역 간 격차를 줄이고 정주 여건을 개선
△ 전년보다 감소한 항목은 『통계연보』에 따로 표시하였다.
■ 신청 자격: 공고일 현재 만 19세 이상인 사람
유학(儒學)은 조선(朝鮮) 사회의 정치(政治)와 교육(敎育)에 깊은 영향을 주었다.
【주문】 상고를 기각한다. 상고비용은 원고가 부담한다.""".splitlines()
HEADINGS = ("추진 배경과 목적", "신청 방법 및 절차", "조사 결과의 요약", "앞으로의 계획", "판단의 근거")
TABLE_WORDS = ("서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원", "합계", "비고")


@dataclass
class Page:
    image: object
    text: str                                   # everything on the page in reading order
    cells: list[list[str]] = field(default_factory=list)
    headings: list[str] = field(default_factory=list)


def font(name: str, size: int):
    from PIL import ImageFont
    file, index = FONTS[name]
    return ImageFont.truetype(str(_FOLDER / file), size, index=index)


def available_fonts() -> list[str]:
    return [name for name, (file, _) in FONTS.items() if (_FOLDER / file).is_file()]


def _wrap(draw, text: str, face, width: float) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        longer = f"{line} {word}".strip()
        if line and draw.textlength(longer, font=face) > width:
            lines.append(line)
            line = word
        else:
            line = longer
    return [*lines, line] if line else lines


def draw_page(kind: str, seed: int, *, name: str = "malgun", dpi: int = 200, points: float = 11) -> Page:
    """`kind`: korean, english, mixed (sentences with numbers and a ruled table), hanja or columns."""
    from PIL import Image, ImageDraw
    pick = random.Random(f"{kind}{seed}")
    pixel = dpi / 72
    width, height, margin = round(595 * pixel), round(842 * pixel), round(60 * pixel)
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    face, big = font(name, round(points * pixel)), font(name, round(points * 1.6 * pixel))
    step = round(points * 1.65 * pixel)
    page = Page(image, "")
    out: list[str] = []

    def write(text: str, x: float, y: float, room: float, face=face, step=step) -> float:
        for line in _wrap(draw, text, face, room):
            draw.text((x, y), line, font=face, fill="black")
            out.append(line)
            y += step
        return y

    room = width - 2 * margin
    y = float(margin)
    title = "Notice of the Meeting" if kind == "english" else pick.choice(HEADINGS)
    page.headings.append(title)
    y = write(title, margin, y, room, big, round(step * 1.7))
    if kind == "columns":
        gap = round(24 * pixel)
        column = (room - gap) / 2
        for x in (margin, margin + column + gap):
            low = y
            for _ in range(4):
                low = write(" ".join(pick.sample(KOREAN, 3)), x, low, column) + step * 0.6
    else:
        source = {"korean": KOREAN, "english": ENGLISH, "mixed": MIXED, "hanja": HANJA}[kind]
        for _ in range(3 if kind == "mixed" else 6):
            text = " ".join(pick.sample(source, 3))
            for paragraph in ([text] if kind != "hanja" else pick.sample(source, 2)):
                y = write(paragraph, margin, y, room) + step * 0.6
    if kind == "mixed":
        rows, columns = pick.randint(4, 8), pick.randint(3, 5)
        page.cells = [["구분", *(f"{2019 + i}년" for i in range(columns - 1))]]
        for word in pick.sample(TABLE_WORDS, rows - 1):
            page.cells.append([word, *(pick.choice((f"{pick.randint(1000, 99999):,}", f"{pick.uniform(0, 100):.1f}%",
                                                    str(pick.randint(0, 9)), "-")) for _ in range(columns - 1))])
        draw_table(draw, page.cells, margin, y, room, step * 1.4, face, round(max(1, dpi / 150)))
        out.extend(cell for row in page.cells for cell in row)
    page.text = "\n".join(out)
    return page


def draw_table(draw, cells, x: float, y: float, room: float, row_height: float, face, line: int) -> None:
    columns = len(cells[0])
    for i in range(len(cells) + 1):
        draw.line((x, y + i * row_height, x + room, y + i * row_height), fill="black", width=line)
    for j in range(columns + 1):
        at = x + j * room / columns
        draw.line((at, y, at, y + len(cells) * row_height), fill="black", width=line)
    for i, row in enumerate(cells):
        for j, cell in enumerate(row):
            draw.text((x + (j + 0.5) * room / columns, y + (i + 0.5) * row_height), cell, font=face, fill="black",
                      anchor="mm")


def wrong(answer: str, read: str) -> tuple[int, int]:
    """Edit distance and length of the answer, spaces not counted (Myers' bit-parallel method)."""
    a, b = "".join(answer.split()), "".join(read.split())
    if not a:
        return len(b), 0
    peq: dict[str, int] = {}
    for i, char in enumerate(a):
        peq[char] = peq.get(char, 0) | 1 << i
    full, top = (1 << len(a)) - 1, 1 << len(a) - 1
    pv, mv, score = full, 0, len(a)
    for char in b:
        eq = peq.get(char, 0)
        xv = eq | mv
        xh = ((eq & pv) + pv ^ pv) | eq
        ph, mh = mv | ~(xh | pv) & full, pv & xh
        score += bool(ph & top) - bool(mh & top)
        ph, mh = (ph << 1 | 1) & full, mh << 1 & full
        pv, mv = mh | ~(xv | ph) & full, ph & xv
    return score, len(a)
