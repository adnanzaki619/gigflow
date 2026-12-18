"""Rules that decide whether a found posting matches the targets: excluded industries / employers, role, level,
place and visa, clearance.

Plain rules, no model call. They are deliberately generous where a text is unclear (the fit check judges the rest)
and strict only where the post itself says no: a level outside the target, a security clearance, no sponsorship
for a country where the candidate has no work authorization.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from .sources import Found

# --- excluded industries / employers -----------------------------------------------

EXCLUDED = "excluded employer or industry"


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", (text or "").lower())) + " "


@dataclass(frozen=True)
class Exclusions:
    """Employers the user does not apply to, by name or by industry (`[exclude]` of the discovery file).

    A posting is excluded when its company name contains a listed employer as whole words, when the company is
    tagged with a listed industry (`industry` of its company entry), or when the company name contains one of
    `name_words` (for sources without a company entry, such as a "Who is hiring" thread). An excluded posting is
    dropped before every other rule and never reaches the list.
    """

    companies: tuple[str, ...] = ()
    industries: tuple[str, ...] = ()
    name_words: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.companies or self.industries or self.name_words)

    def match(self, company: str, industries: Iterable[str] = ()) -> str:
        """Why the company is excluded ("" when it is not): the matching employer, industry or word."""
        name = _words(company)
        for employer in self.companies:
            if _words(employer).strip() and _words(employer) in name:
                return f"employer: {employer}"
        listed = {_words(i) for i in self.industries}
        for industry in industries:
            if _words(industry) in listed:
                return f"industry: {industry}"
        for word in self.name_words:
            if _words(word).strip() and _words(word) in name:
                return f"industry: company name has '{word}'"
        return ""


# --- role ---------------------------------------------------------------------

ENGINEERING = re.compile(r"engineer|developer|programmer|member of (the )?technical staff|\bMTS\b|\bSWE\b|\bSDE\b", re.I)
NOT_ENGINEERING = re.compile(
    r"\bmanager\b|\bdirector\b|\bhead of\b|\bVP\b|vice president|recruit|\bsales\b|account executive|"
    r"\bdesigner\b|product manager|\banalyst\b|\bscientist\b|\bresearcher\b|\bhardware\b|\bfirmware\b|\bRF\b|"
    r"\bmechanical\b|\belectrical\b|\bsilicon\b|\bASIC\b|\bFPGA\b|\bdatacenter\b|\bdata center\b|\bfacilities\b|"
    r"\bnetwork engineer\b|\bIT (support|engineer)\b|\bhelp ?desk\b|\btechnician\b",
    re.I,
)
# Titles outside the targets even when they name Android or AI: model research and training, infrastructure,
# security, support and sales engineering, OS and hardware work.
OFF_TARGET = re.compile(
    r"\bsecurity\b|offensive|\bGRC\b|compliance|\bsupport\b|solutions? engineer|sales engineer|technical account|"
    r"customer engineer|\bSRE\b|site reliability|devops|infrastructure|\binfra\b|\bGPU\b|\bkernel\b|compiler|"
    r"\bperformance\b|systems research|research engineer|\bresearch\b|machine learning|\bML\b|\bMLE\b|\btraining\b|"
    r"\binference\b|\bdata engineer|\banalytics\b|\bBSP\b|\bAOSP\b|\bdriver|\bembedded\b|\bQA\b|quality assurance|"
    r"\btest(ing)? engineer|\bSDET\b|\bbuild engineer|release engineer|\bIT\b|enterprise applications|salesforce|"
    r"\bSAP\b|\bERP\b|\bnetwork|physical design|accelerator|\bchip\b|\bRTL\b|verification engineer|\bsoc\b|"
    r"photonic|\bthermal\b|\bpower\b|\bsilicon\b",
    re.I,
)
CORE_SOFTWARE = re.compile(r"software (engineer|developer|development engineer)|product engineer|full[- ]?stack|"
                           r"back[- ]?end|front[- ]?end|\bmobile\b|application (engineer|developer)|\bSWE\b|\bSDE\b|"
                           r"engineer, product|developer experience|developer productivity|forward[- ]deploy", re.I)
# Places abroad that a title or a location may name (Canada and the United States have their own lists).
ABROAD = re.compile(
    r"united kingdom|\bUK\b|england|london|manchester|edinburgh|ireland|dublin|germany|berlin|munich|m\u00fcnchen|hamburg|"
    r"d\u00fcsseldorf|dusseldorf|frankfurt|france|paris|spain|madrid|barcelona|portugal|lisbon|netherlands|amsterdam|"
    r"belgium|switzerland|zurich|z\u00fcrich|austria|vienna|italy|milan|poland|warsaw|krakow|czech|prague|romania|croatia|"
    r"zagreb|serbia|sweden|stockholm|denmark|copenhagen|norway|oslo|finland|helsinki|estonia|tallinn|lithuania|greece|"
    r"turkey|istanbul|israel|tel aviv|india|bangalore|bengaluru|mumbai|delhi|hyderabad|pune|chennai|singapore|japan|tokyo|"
    r"korea|seoul|china|beijing|shanghai|hong kong|taiwan|taipei|australia|sydney|melbourne|new zealand|auckland|"
    r"brazil|s\u00e3o paulo|sao paulo|mexico|argentina|buenos aires|colombia|bogota|chile|santiago|peru|philippines|"
    r"manila|vietnam|indonesia|jakarta|malaysia|thailand|bangkok|pakistan|nigeria|lagos|kenya|nairobi|south africa|"
    r"cape town|\bEMEA\b|\bAPAC\b|\bLATAM\b|\beurope\b",
    re.I,
)
ANDROID = re.compile(r"\bandroid\b|\bkotlin\b|\bmobile\b", re.I)
IOS_ONLY = re.compile(r"\bios\b|\bswift\b", re.I)
AI = re.compile(
    r"\bAI\b|\bA\.I\.|artificial intelligence|\bLLMs?\b|\bagents?\b|\bagentic\b|machine learning|\bML\b|"
    r"\bgen ?AI\b|generative|applied AI|forward[- ]deploy|developer productivity|developer experience|"
    r"\bcopilot\b|\bcodex\b|\binference\b|\bGPT\b",
    re.I,
)
SOFTWARE = re.compile(r"software|product engineer|full[- ]?stack|back[- ]?end|front[- ]?end|application|platform|"
                      r"\bengineer\b|\bdeveloper\b", re.I)
# Terms that make a general software post an AI-first post when at least two different ones appear.
AI_FIRST_TERMS = {
    "ai-first": r"\bAI[- ]first\b",
    "ai-native": r"\bAI[- ]native\b",
    "coding agents": r"\b(AI )?coding agents?\b|\bAI agents?\b",
    "claude code": r"\bClaude Code\b",
    "cursor": r"\bCursor\b",
    "copilot": r"\bCopilot\b",
    "llm": r"\bLLMs?\b|large language models?",
    "agentic": r"\bagentic\b",
    "ai-assisted": r"\bAI[- ]assisted\b|\bAI[- ]powered development\b|\bAI tooling\b",
    "rag": r"\bRAG\b|retrieval[- ]augmented",
    "mcp": r"\bMCP\b|model context protocol",
}

# --- level --------------------------------------------------------------------

JUNIOR = re.compile(
    r"\bintern(ship)?s?\b|\bco-?op\b|new ?grad|\bgraduate\b|\bjunior\b|\bjr\.?\b|entry[- ]level|early[- ]career|"
    r"\buniversity\b|\bapprentice|\bstudents?\b|\bresidency\b|\bcampus\b|\bfellowship\b|\b(engineer|developer)\s+I\b(?![I/])",
    re.I,
)
ASSOCIATE = re.compile(r"\bassociate\b", re.I)
SENIOR_PLUS = re.compile(r"\bstaff\b|\bprincipal\b|\bdistinguished\b|\barchitect\b|\b(tech(nical)? )?lead\b|"
                         r"\bfellow\b|\b(engineer|developer)\s+(IV|V|VI)\b|\blevel [5-9]\b|\bL[6-9]\b", re.I)
SENIOR = re.compile(r"\bsenior\b|\bsr\.?\b", re.I)
YEARS = re.compile(
    r"(?<![\d.])(\d{1,2})\s*(?:\+|plus|or more)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?\+?\s*years?\b(?P<tail>[^.\n]{0,90})",
    re.I,
)
EXPERIENCE = re.compile(r"experience|professional|industry|building|developing|working|shipping|engineering", re.I)

# --- place, visa, clearance -----------------------------------------------------

CANADA = re.compile(
    r"\bcanada\b|\bcanadian\b|(?-i:\bCAN\b)|toronto|vancouver|montr[eé]al|ottawa|waterloo|kitchener|calgary|"
    r"edmonton|winnipeg|halifax|qu[eé]bec|victoria, bc|burnaby|mississauga|markham|\bontario\b|british columbia|"
    r"\balberta\b|nova scotia|manitoba|saskatchewan|new brunswick|(?-i:\b(ON|BC|AB|QC|NS|MB|SK)\b)(?=\s*(,|$|\)|/|;|-))",
    re.I,
)
NORTH_AMERICA = re.compile(r"north america|\bamericas\b|\bNA\b|\bNAMER\b|\bAMER\b", re.I)
ANYWHERE = re.compile(r"anywhere|worldwide|global|\bfully remote\b(?!.{0,20}\b(US|USA|United States)\b)", re.I)
US = re.compile(
    r"\bunited states\b|(?-i:\bUSA?\b)|\bU\.S\.|new york|\bNYC\b|san francisco|\bSF\b|seattle|austin|boston|chicago|"
    r"los angeles|denver|atlanta|miami|palo alto|mountain view|menlo park|sunnyvale|san jose|bellevue|redmond|"
    r"portland|washington,? dc|(?-i:\b(CA|NY|WA|TX|MA|IL|CO|GA|FL|NJ|VA|OR|UT|NC|PA|AZ|MN|MI|OH|DC)\b)(?=\s*(,|$|\)|/|;|-))",
    re.I,
)
MIDDLE_EAST = re.compile(r"\bUAE\b|united arab emirates|dubai|abu dhabi|riyadh|jeddah|saudi|\bKSA\b|qatar|doha|"
                         r"bahrain|kuwait|\boman\b|muscat|\bcairo\b|egypt|amman|jordan", re.I)
REMOTE = re.compile(r"\bremote\b", re.I)
NO_SPONSOR = re.compile(
    r"(not|unable to|cannot|can't|do not|does not|don't|doesn't|will not|won't|no longer)\s+(be\s+)?"
    r"(able to\s+)?(offer|offering|provide|providing|sponsor|support)\w*\s+(\w+\s+){0,3}?(visa|sponsorship|work authori[sz]ation)|"
    r"\bno\s+(visa\s+)?sponsorship\b|without\s+(the\s+)?(need\s+for\s+)?(current\s+or\s+future\s+)?(visa\s+|employer\s+)?sponsorship|"
    r"sponsorship\s+(is\s+)?not\s+(available|offered|provided|possible)|"
    r"must\s+(have|hold|possess)\s+(the\s+|a\s+|full\s+|existing\s+|valid\s+)*(right|authori[sz]ation|eligibility)\s+to\s+work|"
    r"must\s+be\s+(legally\s+)?(authori[sz]ed|eligible)\s+to\s+work\s+in\s+(the\s+)?(US|U\.S\.|United States|UK|EU|country)\b(?![^.]{0,60}\bsponsor)",
    re.I,
)
SPONSOR = re.compile(
    r"(visa|immigration)\s+(sponsorship|support|assistance)\s+(is\s+)?(available|provided|offered|included)|"
    r"(we|will|can|do|able to)\s+(\w+\s+){0,2}sponsor\s+(\w+\s+){0,2}(visa|work permit|H-?1B)|"
    r"(offer|offers|offering|provide|provides|providing)\s+(\w+\s+){0,2}(visa|immigration)\s+(sponsorship|support)|"
    r"sponsorship\s+(is\s+)?available|relocation\s+(and\s+visa\s+)?(support|assistance|package|bonus)|"
    r"(open|willing)\s+to\s+(candidates\s+who\s+(are\s+willing\s+to\s+)?)?relocat|relocation\s+(is\s+)?(provided|offered|available)",
    re.I,
)
CLEARANCE = re.compile(
    r"security clearance|secret clearance|top secret|\bTS/SCI\b|\bclearance\s+(is\s+)?required|active\s+clearance|"
    r"(obtain|maintain|hold)\s+(and\s+maintain\s+)?(a|an|the)?\s*(\w+\s+)?clearance|eligib\w+\s+(for|to\s+obtain)\s+(a\s+)?(\w+\s+)?clearance|"
    r"\bpolygraph\b|\bITAR\b|\bU\.?S\.?\s+person\b",
    re.I,
)
US_CITIZEN = re.compile(r"\b(US|U\.S\.|United States)\s+citizen(ship)?\b", re.I)
CA_CITIZEN = re.compile(r"\bcanadian\s+citizen(ship)?\b|citizen\s+or\s+permanent\s+resident\s+of\s+canada", re.I)
FRENCH = re.compile(r"\bbilingual\b|\bfrench\b[^.\n]{0,40}(required|essential|mandatory|fluen|proficien|an asset)|"
                    r"(fluent|proficien\w*|fluency)\s+in\s+(english\s+and\s+)?french", re.I)
NOT_FULL_TIME = re.compile(r"\bintern|\bcontract|\btemporary|\bpart[- ]time|\bfreelance", re.I)


@dataclass
class Rules:
    roles: tuple[str, ...] = ("android", "ai")
    exclude_titles: str = ""  # an extra regular expression: titles that match are dropped
    max_years: int = 5  # a post that asks for more is above level II to III
    senior_max_years: int = 4  # a "Senior" post that asks for this or less is a stretch he can try
    associate_min_years: int = 2  # an "Associate" title only when the post asks for this or more
    priority: tuple[str, ...] = ("ai", "android")  # order of the kinds within one fit level, and for the fit checks
    pay_min_cad: int = 110_000  # a stated base range whose top is below this is marked "below range" (never dropped)
    pay_min_usd: int = 150_000

    def kind_rank(self, kind: str) -> int:
        base = kind.split(" ")[0]
        index = self.priority.index(base) if base in self.priority else len(self.priority)
        return index * 2 + (1 if "(post text)" in kind else 0)


@dataclass
class Verdict:
    keep: bool
    reason: str = ""  # why dropped
    kind: str = ""  # android, ai, ai (post text)
    level: str = ""
    remote_rule: str = ""
    tier: int = 9  # 0 Canada, 1 remote that may include Canada, 2 abroad with sponsorship stated, 3 not stated
    blockers: list[str] = field(default_factory=list)
    pay: str = ""  # the stated range, as read
    below_pay: bool = False


# --- pay (a flag, never a filter) -----------------------------------------------

_AMOUNT = r"(\d{2,3}(?:[,.]\d{3})+|\d{2,3}(?:\.\d+)?\s?[kK])"
_CUR = r"(CA\$|C\$|CAD\s?\$?|US\$|USD\s?\$?|\$)"
PAY_RANGE = re.compile(
    _CUR + r"\s?" + _AMOUNT + r"\s?(CAD|USD)?\s*(?:-|\u2013|\u2014|to)\s*" + r"(?:CA\$|C\$|CAD|US\$|USD|\$)?\s?" + _AMOUNT
    + r"\s?(CAD|USD)?",
)


def _money(text: str) -> int:
    text = text.replace(" ", "")
    if text[-1] in "kK":
        return int(float(text[:-1]) * 1000)
    return int(re.sub(r"[,.]", "", text))


def pay(text: str, region: str, rules: Rules) -> tuple[str, bool]:
    """(the stated base range, below the competitive mid-level range?). Region: "Canada", "United States" or other."""
    ranges = []
    for m in PAY_RANGE.finditer(text or ""):
        low, high = _money(m.group(2)), _money(m.group(4))
        if not (30_000 <= low <= high <= 1_000_000):
            continue
        marks = " ".join(x or "" for x in (m.group(1), m.group(3), m.group(5)))
        currency = "CAD" if re.search(r"CA\$|C\$|CAD", marks) else ("USD" if re.search(r"US\$|USD", marks) else "")
        ranges.append((currency, low, high))
    if not ranges:
        return "", False
    home = {"Canada": "CAD", "United States": "USD"}.get(region, "")
    pick = next((r for r in ranges if r[0] == home), None) or next((r for r in ranges if not r[0]), None) or ranges[0]
    currency = pick[0] or home
    label = f"{currency or '$'} {pick[1]:,}-{pick[2]:,}" + (" + equity" if re.search(r"\bequity\b", text, re.I) else "")
    floor = {"CAD": rules.pay_min_cad, "USD": rules.pay_min_usd}.get(currency)
    return label, bool(floor and pick[2] < floor)


# --- the rule pre-pass before the fit check (clear mismatches cost no model call) -----------

US_PERSON_ONLY = re.compile(
    r"(US|U\.S\.|United States) citizens?\s+(or|and)\s+(lawful\s+)?permanent residents?|must be a (US|U\.S\.) citizen|"
    r"green card holders? only|(US|U\.S\.) citizenship (is )?required",
    re.I,
)
OTHER_LANGUAGE = re.compile(
    r"(fluen\w*|proficien\w*|native)\s+(in\s+)?(spanish|german|japanese|portuguese|mandarin|chinese|korean|italian|dutch|"
    r"polish|swedish|hebrew|arabic|turkish)|\b(spanish|german|japanese|portuguese|mandarin|korean|italian|dutch|arabic)[- ]speaking",
    re.I,
)
OFF_STACK_TITLE = re.compile(r"\b(golang|ruby|rails|php|\.net|c#|scala|rust|elixir|c\+\+|ios)\b|\(go\)", re.I)


def prepass(found: Found, verdict: "Verdict") -> str:
    """Why a kept post is a clear mismatch that needs no fit check; "" when the fit check should run."""
    text = found.text or ""
    if US_PERSON_ONLY.search(text):
        return "US citizenship or permanent residence required"
    m = OTHER_LANGUAGE.search(text) or OTHER_LANGUAGE.search(found.title)
    if m:
        return f"another language required ({m.group(0).strip()})"
    if verdict.kind == "ai (post text)":
        m = OFF_STACK_TITLE.search(found.title)
        if m:
            return f"general software post in a stack he does not have ({m.group(0)})"
    return ""


def years_asked(text: str) -> int | None:
    """The largest "N+ years" of experience the post asks for (up to 15), or None."""
    found = []
    for m in YEARS.finditer(text or ""):
        n = int(m.group(1))
        context = text[max(0, m.start() - 60): m.end()]
        own = text[m.start(): m.end()]
        if 0 < n <= 15 and EXPERIENCE.search(context) and not re.search(r"\b(old|ago|history|anniversary|in business)\b", own, re.I):
            found.append(n)
    return max(found) if found else None


def ai_first_terms(text: str) -> list[str]:
    return [name for name, pattern in AI_FIRST_TERMS.items() if re.search(pattern, text or "", re.I)]


def role_kind(found: Found, rules: Rules) -> str:
    title = found.title
    if not ENGINEERING.search(title) or NOT_ENGINEERING.search(title) or OFF_TARGET.search(title):
        return ""
    if "android" in rules.roles and ANDROID.search(title) and not (IOS_ONLY.search(title) and not re.search(r"android", title, re.I)):
        return "android"
    if "ai" in rules.roles:
        if AI.search(title):
            return "ai"
        if CORE_SOFTWARE.search(title) and len(ai_first_terms(found.text)) >= 3:
            return "ai (post text)"
    return ""


def worth_reading(title: str) -> bool:
    """Is the page of a post with this title worth a request? (Boards whose list has no text: an engineering title
    that is not clearly off target; `role_kind` decides later, with the text.)"""
    return bool(ENGINEERING.search(title or "")) and not NOT_ENGINEERING.search(title) and not OFF_TARGET.search(title)


def title_place(title: str) -> str:
    """A place that a title names after a dash or in brackets ("Engineer - London", "Engineer (Remote, US)")."""
    parts = re.findall(r"\(([^)]*)\)|\s[-\u2013\u2014|]\s+(.*)$", title or "")
    text = "; ".join(x for pair in parts for x in pair if x)
    return text if any(r.search(text) for r in (CANADA, US, MIDDLE_EAST, ABROAD)) else ""


def place(found: Found, sponsors: bool) -> tuple[bool, str, int, list[str], str]:
    """(eligible, remote rule, tier, blockers, reason if not eligible)."""
    named = title_place(found.title)
    # A title that names a place decides it (one post per city is common); else the location fields.
    where = named if named else found.location
    text = found.text or ""
    remote = found.remote or bool(REMOTE.search(where))
    no_sponsor = bool(NO_SPONSOR.search(text))
    stated = bool(SPONSOR.search(text)) and not no_sponsor
    if CANADA.search(where):
        if remote and re.search(r"remote[^;]{0,25}canad|canad[^;]{0,25}remote", where, re.I):
            return True, "Remote (Canada)", 0, [], ""
        return True, "Canada" + (" (remote option)" if remote else ""), 0, [], ""
    abroad = bool(US.search(where) or MIDDLE_EAST.search(where) or ABROAD.search(where))
    if remote and (NORTH_AMERICA.search(where) or ANYWHERE.search(where)) and not abroad:
        return True, "Remote (" + ("North America" if NORTH_AMERICA.search(where) else "anywhere") + ")", 1, \
            ["check that Canada is allowed"], ""
    if remote and not abroad:
        return True, "Remote (country not stated)", 1, ["check that Canada is allowed"], ""
    if not where.strip():
        return True, "location not stated", 3, ["location not stated"], ""
    region = "United States" if US.search(where) else ("Middle East" if MIDDLE_EAST.search(where) else "abroad")
    if no_sponsor:
        return False, "", 9, [], f"{region}: the post says no visa sponsorship"
    if region == "United States" and US_CITIZEN.search(text):
        return False, "", 9, [], "United States: citizenship asked"
    if stated:
        label = "relocation stated" if region == "Middle East" and not re.search(r"visa|sponsor", text, re.I) else "sponsorship stated"
        return True, f"{region}, {label}", 2, [], ""
    if sponsors:
        return True, f"{region}, sponsorship not stated", 3, ["visa sponsorship not stated in the post"], ""
    return False, "", 9, [], f"{region}: sponsorship not stated and the employer is not marked as a sponsor"


def judge(found: Found, rules: Rules, sponsors: bool = False) -> Verdict:
    """The verdict of the rules for one posting."""
    kind = role_kind(found, rules)
    if kind and rules.exclude_titles and re.search(rules.exclude_titles, found.title, re.I):
        kind = ""
    if not kind:
        return Verdict(False, "role: not an Android or AI-first engineering post")
    title, text = found.title, found.text or ""
    if JUNIOR.search(title) or re.search(r"\bintern", found.employment, re.I):
        return Verdict(False, "level: intern, new graduate, junior or entry level", kind)
    if SENIOR_PLUS.search(title):
        return Verdict(False, "level: staff, principal, lead or above", kind)
    years = years_asked(text)
    blockers: list[str] = []
    level = f"{years}+ years" if years else "years not stated"
    if ASSOCIATE.search(title):
        if years is None or years < rules.associate_min_years:
            return Verdict(False, f"level: Associate title asking under {rules.associate_min_years} years", kind)
        level = f"Associate, {years}+ years"
    elif SENIOR.search(title):
        if years is not None and years > rules.senior_max_years:
            return Verdict(False, f"level: Senior post asking {years}+ years", kind)
        level = f"Senior (stretch), {level}"
        blockers.append("Senior title (stretch)")
    elif years is not None and years > rules.max_years:
        return Verdict(False, f"level: asks {years}+ years", kind)
    if CLEARANCE.search(text) or CLEARANCE.search(title):
        return Verdict(False, "security clearance required", kind)
    ok, rule, tier, more, why = place(found, sponsors)
    if not ok:
        return Verdict(False, why, kind)
    blockers += more
    if CA_CITIZEN.search(text):
        blockers.append("Canadian citizenship or PR asked")
    if NO_SPONSOR.search(text):
        blockers.append("the post says no visa sponsorship" + (" (fine for a Canada role)" if tier == 0 else ""))
    if FRENCH.search(text):
        blockers.append("French asked")
    if found.employment and NOT_FULL_TIME.search(found.employment):
        blockers.append(found.employment)
    region = "Canada" if tier == 0 or "Canada" in rule else ("United States" if rule.startswith("United States") else "")
    stated, below = pay(text, region, rules)
    if below:
        blockers.append("pay below range")
    return Verdict(True, "", kind, level, rule, tier, blockers, stated, below)
