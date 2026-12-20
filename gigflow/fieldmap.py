"""The rule table for common form fields: matched by attributes, answered from the profile, no model call.

A field is recognized by, in this order: its `autocomplete` token (the HTML standard names: given-name, email,
postal-code ...), its `name`, `id` or `data-automation-id` (split into words: "legalNameSection_firstName" ->
"legal name section first name"), its `aria-label`, its label, and its placeholder. The first rule that matches
wins, and the rules are ordered so that a narrower one comes first ("email address" is an email, not an address).

Recognized: first, last and full name, email, phone (and its device type), LinkedIn, GitHub, website, street address, city, province or
state, country, postal code, work authorization, sponsorship, "how did you hear", pronouns.

The answer comes from the profile, the same values as the standing answers of `formanswers.py`. Questions whose
answer depends on their wording (work authorization and sponsorship name a country; "how did you hear" is his
call when required) go through the standing-answer rules with the real label; if the label does not say enough,
the field is left to him with the reason. Nothing is invented: a profile value that is missing gives no answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from . import formanswers as fa


@dataclass(frozen=True)
class Attrs:
    """What the page says about one field."""
    label: str = ""
    name: str = ""
    id: str = ""
    autocomplete: str = ""
    aria: str = ""  # aria-label (a label taken from aria-labelledby is the label)
    placeholder: str = ""
    automation: str = ""  # data-automation-id (Workday) or data-testid / data-qa
    section: str = ""  # enclosing fieldset legends, even when the label is just "Email"

    @classmethod
    def of(cls, q: dict[str, Any]) -> "Attrs":
        """From a field of the page scan (fill.SCAN_JS or formscan.scan_html)."""
        return cls(*(str(q.get(k) or "") for k in ("label", "name", "id", "autocomplete", "aria", "placeholder",
                                                   "automation", "section")))


SHORT_LABEL = 8  # words: a longer label is a question, not a plain value
TEXTLIKE = ("text", "long", "location", "other", "")
CHOICE = ("select", "boolean", "text", "other", "")


@dataclass(frozen=True)
class Rule:
    key: str
    autocomplete: tuple[str, ...]  # tokens of the autocomplete attribute
    words: str  # regular expression over the words of name / id / automation id / aria-label / label / placeholder
    label: str = ""  # a stricter expression for the human label and the placeholder ("" = `words`)
    never: str = ""  # words that rule the match out
    kinds: tuple[str, ...] = TEXTLIKE
    question: bool = False  # a question (its label may be long); a plain value matches a short label only


_NOT_NAME = r"\b(preferred|middle|nick ?name|company|employer|school|university|reference|referr\w*|manager|user ?name|file)\b"
RULES: tuple[Rule, ...] = (
    Rule("email", ("email",), r"\be ?mail\b", never=r"\b(confirm|verify|opt|consent|subscribe|alert|newsletter|marketing|re ?enter)\b"),
    Rule("first_name", ("given-name",), r"\b(?:first|given|fore) ?name\b|\bfname\b", never=_NOT_NAME),
    Rule("last_name", ("family-name",), r"\b(?:last|family|sur) ?name\b|\blname\b|\bsurname\b", never=_NOT_NAME),
    Rule("full_name", ("name",), r"\b(?:full|legal|your|candidate|applicant) name\b|^name$", never=_NOT_NAME),
    Rule("phone", ("tel", "tel-national"), r"\b(?:phone|mobile|telephone|cell)\b(?: number)?|\btel\b",
         never=r"\b(type|extension|ext|code|device|country|prefix)\b"),
    Rule("phone_type", (), r"\bphone (?:device )?type\b|\b(?:phone )?device type\b", kinds=CHOICE),
    Rule("linkedin", (), r"\blinked ?in\b"),
    Rule("github", (), r"\bgit ?hub\b"),
    Rule("website", ("url",), r"\b(?:website|web site|portfolio|personal (?:site|url|page)|blog|homepage)\b",
         never=r"\b(linked ?in|git ?hub|company)\b"),
    Rule("postal_code", ("postal-code",), r"\b(?:postal|zip|post) ?code\b|\bzip\b|\bpostcode\b"),
    Rule("city", ("address-level2",), r"\bcity\b|\btown\b|\bmunicipality\b",
         label=r"^(?:(?:home|current|address) )?(?:city|town)(?: of residence)?$", never=r"\b(country|state|province)\b"),
    # Workday names the province or state list "countryRegion" (a region of the country), its country list "country".
    Rule("province", ("address-level1",), r"\b(?:province|state|region|territory)\b|\bcountry ?region\b",
         label=r"^(?:province|state|region|province ?/? ?state|state ?/? ?province|province or state|state or province)"
               r"(?: or territory)?$",
         never=r"\b(statement|united)\b|\bcountry\b(?! ?region)", kinds=CHOICE),
    Rule("country", ("country", "country-name"), r"\bcountry\b",
         label=r"^country(?: of residence| region|/region| or region)?$",
         never=r"\b(phone|code|dial|citizenship|birth|nationality|passport)\b", kinds=CHOICE),
    Rule("address", ("street-address", "address-line1"), r"\baddress(?: line)? ?1\b|\bstreet\b|\baddress\b",
         label=r"^(?:(?:street|home|mailing|current|residential) )?address(?: line ?1)?$|^street(?: address)?$",
         never=r"\b(e ?mail|line ?2|2|ip|web|url)\b"),
    Rule("sponsorship", (), r"\bspons?or", kinds=CHOICE, question=True),
    Rule("work_authorization", (), r"\b(?:authori[sz]ed|authori[sz]ation|eligib\w*|legally|right to work|work permit)\b",
         never=r"\bspons?or", kinds=CHOICE, question=True),
    Rule("how_heard", (), r"\bhow did you (?:hear|find|learn)\b|\bhear about\b|\b(?:referral|application|candidate) source\b"
                          r"|^source$|\bwhere did you (?:hear|find|see)\b", kinds=CHOICE, question=True),
    Rule("pronouns", (), r"\bpronouns?\b", kinds=CHOICE, question=True),
)
BY_KEY = {r.key: r for r in RULES}


def words(text: str) -> str:
    """'legalNameSection_firstName' -> 'legal name section first name'; 'job_application[email]' -> 'job application email'."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def _autocomplete_tokens(value: str) -> list[str]:
    return [t for t in (value or "").lower().split() if t not in ("on", "off", "shipping", "billing", "home", "work")
            and not t.startswith("section-")]


def other_contact(attrs: Attrs) -> bool:
    return fa.other_contact(" ".join(words(raw) for raw in vars(attrs).values()))


def classify(attrs: Attrs, kind: str = "") -> tuple[str, str] | None:
    """(rule key, what matched: autocomplete, name, id, automation, aria, label or placeholder) or None."""
    if other_contact(attrs):
        return None
    candidates = [r for r in RULES if not kind or kind in r.kinds]
    label = words(f"{attrs.label} {attrs.aria}")
    tokens = _autocomplete_tokens(attrs.autocomplete)
    for r in candidates:
        if r.never and re.search(r.never, label):
            continue
        if any(t in r.autocomplete for t in tokens):
            return r.key, "autocomplete"
    for how, raw in (("automation", attrs.automation), ("name", attrs.name), ("id", attrs.id), ("aria", attrs.aria),
                     ("label", attrs.label), ("placeholder", attrs.placeholder)):
        text = words(raw)
        if not text or (how in ("id", "name", "automation") and re.fullmatch(r"(?:question|field|input|q|k)? ?\d+.*", text)):
            continue
        human = how in ("label", "placeholder", "aria")
        for r in candidates:
            if r.never and re.search(r.never, label):
                continue
            if human and not r.question and len(text.split()) > SHORT_LABEL:
                continue  # "Tell us about a project, with a link to your portfolio" is not a website field
            pattern = r.label if (how in ("label", "placeholder", "aria") and r.label) else r.words
            if re.search(pattern, text) and not (r.never and re.search(r.never, text)):
                return r.key, how
    return None


def _get(profile: dict[str, Any], *path: str) -> str:
    node: Any = profile
    for p in path:
        node = node.get(p) if isinstance(node, dict) else None
    return "" if node is None or isinstance(node, (dict, list)) else str(node).strip()


def answer(key: str, how: str, f: fa.Field, profile: dict[str, Any], now: datetime) -> fa.Standing | None:
    """The profile's answer for a recognized field; None when the profile has no value."""
    note = f"rule table: {key.replace('_', ' ')} (matched by {how})"

    def value(text: str, *ids: str) -> fa.Standing | None:
        if not text or text.lower() == "ask":
            return None
        picked, flag = fa.pick_option(f, text)
        return fa.Standing(picked, tuple(f"profile:{i}" for i in ids), note=note, flags=(flag,) if flag else ())

    contact = lambda k: _get(profile, "contact", k)  # noqa: E731
    if key in ("first_name", "last_name", "email", "phone", "phone_type", "linkedin", "github"):
        return value(contact(key), f"contact.{key}")
    if key == "full_name":
        full = contact("full_name") or " ".join(x for x in (contact("first_name"), contact("last_name")) if x)
        return value(full, "contact.full_name")
    if key == "website":
        if contact("website"):
            return value(contact("website"), "contact.website")
        st = value(contact("github"), "contact.github")
        return fa.Standing(st.answer, st.ids, note=f"{note}; his GitHub is the website he gives") if st else None
    if key == "pronouns":
        return value(contact("pronouns") or _get(profile, "pronouns"), "contact.pronouns")
    if key == "address":
        return value(_get(profile, "location", "street_address"), "location.street_address")
    if key == "city":
        place = "address_city" if _get(profile, "location", "address_city") else "city"
        return value(_get(profile, "location", place), f"location.{place}")
    if key == "province":
        return value(_get(profile, "location", "region"), "location.region")
    if key == "country":
        return value(_get(profile, "location", "country"), "location.country")
    if key == "postal_code":
        return value(_get(profile, "location", "postal_code"), "location.postal_code")
    # The answer depends on the wording: the standing-answer rules read the real label.
    st = fa.standing_answer(f, profile, now)
    if st is not None:
        return fa.Standing(st.answer, st.ids, st.needs, "; ".join(x for x in (note, st.note) if x), st.flags)
    what = {"work_authorization": "work authorization", "sponsorship": "sponsorship", "how_heard": "how did you hear"}[key]
    if f.required:
        return fa.Standing(needs=f"{what}: recognized by its {how}, but the wording does not say enough "
                                 "(which country, which answer): he answers it", note=note)
    return fa.Standing("", note=f"{note}; optional, left empty (the wording does not say enough)")


def match(attrs: Attrs, f: fa.Field, profile: dict[str, Any], now: datetime) -> tuple[str, fa.Standing] | None:
    """(rule key, answer) for a field the table recognizes and the profile answers; None otherwise."""
    found = classify(attrs, f.kind)
    if found is None:
        return None
    st = answer(found[0], found[1], f, profile, now)
    return (found[0], st) if st is not None else None
