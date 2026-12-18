"""Read only explicit propositions in Korean quotation requests."""

import re

QUOTE = re.compile(r"인용|발췌|그대로|원문(?:으로|에서|을 (?:보여|옮겨|읽어))")
STATEMENTS = re.compile(r"[\r\n]|(?<=[.!?。！？])\s+")
SOURCE_LEAD = re.compile(r"^(?:[가-힣]{1,20} ){0,3}자료에서 ")
NEGATED = re.compile(r"아니|아닌|아님|아닙|않|없|불가|미제공|(?<!\w)(?:안|못)(?!\w)")
_OPEN = re.compile(
    r"누구|무엇|어디|언제|어느|어떤|몇 *시|관련|비교|대조|차이|맞는지|사실인지|여부|"
    r"정정|수정|잘못|틀린|또는|각각|모두|말고|인용하지|발췌하지|"
    r"(?:기사|문서|자료|사이트|페이지|링크)[을를]? *(?:찾|검색)"
)
_REPORT = re.compile(r"(.+?)(?:이?라|(?:이었|였)다|(?<=다))[고는] ([가-힣 ]{1,70})[.?!。！？]?$")
# Retain the local predicate stem in a coordinated pair such as "시작하고 ...".
COORDINATE = re.compile(r"(?:(?<=[이하되렸썼])(?:고|으?며),?|고(?= [가-힣]{1,12}[은는] )|[,，]) +")
COPULA = re.compile(r"(?:입니다|이?다|(?:이었|였)(?:다|습니다)|이)$")


def asserted_quote(query):
    """A supplied answer before -라고/-다는, not an open question about a label."""
    if (len(query) > 240 or _OPEN.search(query)
            or not (match := _REPORT.fullmatch(query)) or not QUOTE.search(match[2])):
        return None
    return SOURCE_LEAD.sub("", match[1])


def prose(body):
    for part in STATEMENTS.split(body):
        part = " ".join(part.split())
        if part and not part.startswith("#"):
            yield part.rstrip(".。!")
