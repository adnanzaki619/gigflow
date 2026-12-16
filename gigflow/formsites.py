"""Job boards that the form tool of the workspace does not read: iCIMS and BambooHR.

- BambooHR publishes each opening with its application fields as JSON (`/careers/<id>/detail`, the data of its own
  careers page). The posting text and the form are read from there.
- iCIMS shows the posting inside an iframe; the frame is the same page with `in_iframe=1`, and it carries the
  structured data (JSON-LD `JobPosting`). The application form sits behind the iCIMS sign-in (email, a consent box,
  a CAPTCHA, an account), so it cannot be read before he signs in: the reader says so and names the text limits
  that iCIMS forms have (seen 2026-12-15; the form shows them only on submit).

Both are plain public GET requests that the sites answer. An HTTP error is a refusal: it is reported, and nothing
else is tried. Everything read from the web is untrusted data.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from typing import Any, Callable

from . import intake

Fetch = Callable[[str], tuple[str, str]]  # url -> (final url, text); raises intake.IntakeError

_ICIMS = re.compile(r"^(?:[a-z0-9-]+\.)*icims\.com$")
_BAMBOO = re.compile(r"^([a-z0-9-]+)\.bamboohr\.com$")
ICIMS_LIMITS = "Text limits on iCIMS forms: 700 characters for a long text, 300 for a short one (shown only on submit)."


def board_of(url: str) -> str:
    """'icims', 'bamboohr' or ''."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if _ICIMS.match(host) and re.search(r"/jobs/\d+", urllib.parse.urlsplit(url).path):
        return "icims"
    if _BAMBOO.match(host) and re.search(r"/careers/\d+", urllib.parse.urlsplit(url).path):
        return "bamboohr"
    return ""


# --- iCIMS ---------------------------------------------------------------------------------------

def icims_frame_url(url: str) -> str:
    """The address of the frame that holds the posting: the job page with in_iframe=1."""
    parts = urllib.parse.urlsplit(url)
    m = re.match(r"(/jobs/\d+(?:/[^/?#]+)?)", parts.path)
    path = m.group(1) if m else parts.path
    if not path.rstrip("/").endswith("/job"):
        path = path.rstrip("/") + "/job"
    return urllib.parse.urlunsplit((parts.scheme or "https", parts.netloc, path, "in_iframe=1", ""))


def job_posting_ld(page: str) -> dict[str, Any] | None:
    """The first JSON-LD object of type JobPosting in a page, or None."""
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, re.I | re.S):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        for item in data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return None


def _ld_location(ld: dict[str, Any]) -> str:
    places = ld.get("jobLocation") or []
    places = places if isinstance(places, list) else [places]
    names = []
    for p in places:
        a = (p or {}).get("address") or {}
        if isinstance(a, dict):
            parts = [str(a.get(k) or "") for k in ("addressLocality", "addressRegion", "addressCountry")]
            text = ", ".join(x for x in parts if x and x.upper() != "UNAVAILABLE")
            if text and text not in names:
                names.append(text)
    remote = "Remote" if str(ld.get("jobLocationType", "")).upper() == "TELECOMMUTE" else ""
    return "; ".join(x for x in [*names, remote] if x)


def read_icims(url: str, fetch: Fetch | None = None) -> intake.Posting:
    frame = icims_frame_url(url)
    _, page = (fetch or intake.fetch_page)(frame)  # PageRefused (an HTTP error) goes to the caller: respected
    ld = job_posting_ld(page)
    if not ld:
        raise intake.IntakeError("the iCIMS page has no structured posting data")
    org = ld.get("hiringOrganization") or {}
    company = org.get("name", "") if isinstance(org, dict) else str(org)
    company = re.sub(r"\s+(?:Inc|Corp|Ltd|LLC)\.?$", "", str(company)).strip()
    text = intake.html_to_text(html.unescape(str(ld.get("description") or "")))
    return intake.Posting(url, company, str(ld.get("title") or ""), _ld_location(ld), text, page=page)


def icims_form(url: str) -> tuple[int, str]:
    """No public form: (2, what to do). Exit code 2 is 'a board that the tool cannot read'."""
    return 2, (f"Board: iCIMS. The application form is behind the iCIMS sign-in (email step, a consent box, a CAPTCHA "
               f"and an account): it cannot be read before Adnan signs in. {ICIMS_LIMITS} The form filler reads the "
               f"fields after his sign-in. Start page: {url}")


# --- BambooHR ------------------------------------------------------------------------------------

def bamboo_detail_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    m = re.search(r"/careers/(\d+)", parts.path)
    return f"https://{parts.hostname}/careers/{m.group(1) if m else ''}/detail"


def _bamboo_json(url: str, fetch: Fetch | None) -> dict[str, Any]:
    _, text = (fetch or intake.fetch_page)(bamboo_detail_url(url))
    try:
        data = json.loads(text)
    except ValueError:
        raise intake.IntakeError("the BambooHR answer is not JSON") from None
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, dict) or not isinstance(result.get("jobOpening"), dict):
        raise intake.IntakeError("the BambooHR answer has no job opening")
    return result


def read_bamboohr(url: str, fetch: Fetch | None = None) -> intake.Posting:
    job = _bamboo_json(url, fetch)["jobOpening"]
    loc = job.get("location") or {}
    where = ", ".join(str(loc.get(k)) for k in ("city", "state", "addressCountry") if loc.get(k))
    if str(job.get("locationType")) == "1" or job.get("isRemote"):
        where = (where + "; remote").strip("; ")
    text = intake.html_to_text(html.unescape(str(job.get("description") or "")))
    extra = [f"{k}: {job[v]}" for k, v in (("Compensation", "compensation"), ("Department", "departmentLabel"),
                                            ("Employment", "employmentStatusLabel")) if job.get(v)]
    if extra:
        text = text + "\n\n" + "\n".join(extra)
    company = intake._org_name(_BAMBOO.match((urllib.parse.urlsplit(url).hostname or "").lower()).group(1))
    return intake.Posting(url, company, str(job.get("jobOpeningName") or "").strip(), where, text)


_BAMBOO_TYPES = {"resumeFileId": "File", "coverLetterFileId": "File", "dateAvailable": "Date",
                 "email": "Email", "phone": "Phone"}


def _options(value: Any) -> list[str]:
    return [str(o.get("text", "")).strip() for o in value if isinstance(o, dict) and str(o.get("text", "")).strip()] \
        if isinstance(value, list) else []


def _line(label: str, type_: str, required: bool, options: list[str], note: str = "") -> str:
    label = " ".join(label.replace("[", "(").replace("]", ")").split())
    out = f"- {label} [{type_}; {'REQUIRED' if required else 'optional'}]"
    if options:
        out += " Options: " + " / ".join(o.replace(" / ", ", ") for o in options)
    if note:
        out += f" Note: {note}"
    return out


def bamboohr_form(url: str, fetch: Fetch | None = None) -> tuple[int, str]:
    """The form in the text format of tools\\show-form.ps1: (0, text), or (1, why) when it could not be read."""
    try:
        result = _bamboo_json(url, fetch)
    except intake.IntakeError as e:
        return 1, f"ERROR: the BambooHR form was not read: {e}"
    job, fields = result["jobOpening"], result.get("formFields") or {}
    loc = job.get("location") or {}
    out = [f"Board: BambooHR. Post: {job.get('jobOpeningName', '').strip()} | {loc.get('city', '')}",
           f"Form page: {url}"]
    eeo = []
    for key, f in fields.items():
        if key == "customQuestions":
            for q in f if isinstance(f, list) else []:
                if not isinstance(q, dict):
                    continue
                label = str(q.get("question") or q.get("label") or "").strip()
                kind = str(q.get("type") or "String")
                options = _options(q.get("options"))
                type_ = {"long": "LongText", "textarea": "LongText", "checkbox": "Boolean", "yes_no": "Boolean",
                         "select": "ValueSelect", "radio": "ValueSelect"}.get(kind.lower(), "LongText" if not options else "ValueSelect")
                if label:
                    out.append(_line(label, type_, bool(q.get("isRequired")), options))
            continue
        if isinstance(f, list):
            if f:
                eeo.append(key)
            continue
        if not isinstance(f, dict) or not f.get("label"):
            continue
        options = _options(f.get("options"))
        type_ = _BAMBOO_TYPES.get(key, "ValueSelect" if options else "String")
        out.append(_line(str(f["label"]), type_, bool(f.get("isRequired")), options))
    if eeo:
        out.append("- Voluntary questions about gender, ethnicity, veteran status or disability (asked after the form).")
    return 0, "\n".join(out) + "\n"


# --- one entry point for the form reader ------------------------------------------------------------

def read_form(url: str, fetch: Fetch | None = None) -> tuple[int, str] | None:
    """(exit code, text) like tools\\show-form.ps1 for the boards of this module; None for other links."""
    board = board_of(url)
    if board == "icims":
        return icims_form(url)
    if board == "bamboohr":
        return bamboohr_form(url, fetch)
    return None
