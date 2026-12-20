"""The pay range a posting states in its text: currency, low, high and period (year or hour).

Conservative on purpose: a range is read only when it carries a currency mark, its period is stated or clear from the
amounts, and the text gives one range for the region. Anything ambiguous (two different ranges for the same region, a
range per month, a figure that could be hourly or in thousands, mixed currencies inside one range) gives no range.

Read forms include "$120,000 - $145,000", "CA$131,800 to CA$150,000", "CAD 120K-145K", "$120-145k",
"120 000 $ à 145 000 $" (French Canadian), "£50,000 - £60,000", "€60.000 - €70.000", "$45 - $60 per hour" and
"between USD 140,000 and 160,000 per year".
"""
from __future__ import annotations

import re
from dataclasses import dataclass

HOURS_PER_YEAR = 2080  # 40 hours x 52 weeks, only to sort an hourly range among yearly ones

_SPACES = re.compile(r"[    ]")
_CUR = r"(?:CA\$|C\$|CAD ?\$?|US\$|USD ?\$?|£|GBP|€|EUR|\$)"
# A grouped amount (120,000 / 120 000 / 120.000, optional cents), an amount in thousands (120K, 120.5k), or a plain one.
_AMT = r"(?:\d{1,3}(?:[,. ]\d{3})+(?:[.,]\d{1,2})?(?!\d)|\d{1,4}(?:[.,]\d+)?\s?[kK]\b|\d{1,7}(?:[.,]\d{1,2})?(?![\d,]))"
_NOT_AFTER = r"(?!\s?(?:[mMbB]illion|[mMbB]n?\b|%|\+?\s?years?\b|\+?\s?ans?\b))"
RANGE = re.compile(
    rf"(?<![\w.,])(?P<c1>{_CUR})?\s?(?P<a1>{_AMT}){_NOT_AFTER}\s?(?P<c2>{_CUR})?"
    r"\s*(?:-|–|—|to|à|and)\s*"
    rf"(?P<c3>{_CUR})?\s?(?P<a2>{_AMT}){_NOT_AFTER}\s?(?P<c4>{_CUR})?",
)
YEAR = re.compile(r"per\s+(?:year|annum)|/\s?(?:year|yr|annum|an)\b|\ba\s+year|\bannual(?:ly)?\b|\byearly\b|"
                  r"par\s+(?:année|annee|an)\b|\bannuel(?:le)?\b|\bp\.a\.", re.I)
HOUR = re.compile(r"per\s+hour|/\s?(?:hour|hr|h|heure)\b|an\s+hour|\bhourly\b|\bhr\b|de\s+l['’]heure|"
                  r"par\s+heure|\bà\s+l['’]heure|\btaux\s+horaire|\bhoraire\b", re.I)
OTHER = re.compile(r"per\s+(?:month|week|day)|/\s?(?:month|mo|week|wk|day)\b|\bmonthly\b|\bweekly\b|\bdaily\b|"
                   r"par\s+(?:mois|semaine|jour)\b|\bmensuel", re.I)
CURRENCY_WORD = re.compile(r"\b(CAD|USD|GBP|EUR)\b")
MARKS = {"CA$": "CAD", "C$": "CAD", "CAD": "CAD", "US$": "USD", "USD": "USD", "£": "GBP", "GBP": "GBP",
         "€": "EUR", "EUR": "EUR", "$": "$"}
HOME = {"Canada": "CAD", "United States": "USD", "United Kingdom": "GBP"}


@dataclass(frozen=True)
class PayRange:
    currency: str  # CAD, USD, GBP, EUR, or "$" when the text and the region do not say which dollar
    low: float
    high: float
    period: str  # "year" or "hour"

    @property
    def label(self) -> str:
        if self.period == "hour":
            return f"{self.currency} {_num(self.low)}-{_num(self.high)}/hour"
        return f"{self.currency} {self.low:,.0f}-{self.high:,.0f}"

    @property
    def yearly_high(self) -> float:
        """The top of the range per year (an hourly top x 2080), for sorting and a minimum."""
        return self.high * (HOURS_PER_YEAR if self.period == "hour" else 1)


def _num(x: float) -> str:
    return f"{x:,.2f}".rstrip("0").rstrip(".")


def _amount(text: str) -> tuple[float, bool]:
    """(value, written in thousands). "120,000" / "120 000" / "120.000" -> 120000; "120K" -> 120000; "45.50" -> 45.5."""
    t = text.replace(" ", "")
    if t[-1] in "kK":
        return float(t[:-1].replace(",", ".")) * 1000, True
    m = re.fullmatch(r"(\d{1,3}(?:[,.]\d{3})+)(?:[.,](\d{1,2}))?", t)
    if m:
        return float(re.sub(r"[,.]", "", m.group(1)) + (f".{m.group(2)}" if m.group(2) else "")), False
    return float(t.replace(",", ".")), False


def _mark(token: str) -> str:
    """'CAD $' / 'CAD$' -> 'CAD'; other marks as written."""
    t = re.sub(r"\s", "", token)
    return t[:3] if t in ("CAD$", "USD$") else t


def _period(before: str, after: str) -> str:
    """"year", "hour", "other" (month, week, day), "" (not stated) or "both" (ambiguous)."""
    for window in (after, before):
        found = {name for name, rx in (("year", YEAR), ("hour", HOUR), ("other", OTHER)) if rx.search(window)}
        if len(found) > 1:
            return "both"
        if found:
            return found.pop()
    return ""


def ranges(text: str) -> list[PayRange]:
    """Every clear range of the text, in order, without repeats. "$" stays "$" (the region decides in `parse`)."""
    text = _SPACES.sub(" ", text or "")
    out: list[PayRange] = []
    for m in RANGE.finditer(text):
        marks = {MARKS[_mark(c)] for c in (m.group("c1"), m.group("c2"), m.group("c3"), m.group("c4")) if c}
        if not marks:
            continue  # "3-5 years", "100-200 people": no currency, no pay
        specific = marks - {"$"}
        if len(specific) > 1 or ("$" in marks and specific - {"CAD", "USD"}):
            continue  # two currencies inside one range
        # The words around the range, up to the next or previous amount (another range has its own period).
        after = re.split(r"[\d$£€]", text[m.end(): m.end() + 40])[0]
        before = re.split(r"[\d$£€]", text[max(0, m.start() - 60): m.start()])[-1]
        currency = specific.pop() if specific else "$"
        if currency == "$":
            near = set(CURRENCY_WORD.findall(after.split(";")[0].split("\n")[0])) & {"CAD", "USD"}
            currency = near.pop() if len(near) == 1 else "$"
        (low, low_k), (high, high_k) = _amount(m.group("a1")), _amount(m.group("a2"))
        if high_k and not low_k and low < 1000:
            low *= 1000  # "$120-145k"
        period = _period(before, after)
        if period in ("other", "both"):
            continue
        if not period:
            period = "year" if low >= 20_000 else ""  # "$45-60" with no period could be hourly or in thousands
        if period == "year" and not (20_000 <= low <= high <= 1_000_000):
            continue
        if period == "hour" and not (10 <= low <= high <= 500):
            continue
        if not period:
            continue
        r = PayRange(currency, low, high, period)
        if r not in out:
            out.append(r)
    return out


def parse(text: str, region: str = "") -> PayRange | None:
    """The one range the text states for the region ("Canada", "United States", "United Kingdom" or ""), or None.
    A bare "$" takes the region's dollar. Two different ranges left for the region are ambiguous: None."""
    found = ranges(text)
    if not found:
        return None
    home = HOME.get(region, "")
    if home in ("CAD", "USD"):
        found = [PayRange(home, r.low, r.high, r.period) if r.currency == "$" else r for r in found]
    picks = [r for r in found if r.currency == home] if home else []
    if not picks:
        picks = list(dict.fromkeys(found))
        if len({r.currency for r in picks}) > 1:
            return None  # ranges in several currencies, none for the region: no guess
    picks = list(dict.fromkeys(picks))
    return picks[0] if len(picks) == 1 else None
