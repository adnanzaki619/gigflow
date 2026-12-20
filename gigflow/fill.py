"""The form filler (M4): fill the application form of one job in a browser, up to the Review 2 card.

It drives his installed Chrome (Playwright, `channel="chrome"`) with a dedicated profile in the private data
folder. It fills what is decided: the approved answers of Review 1 (answers.json) and, for a question that the
saved form did not list (the voluntary questions, for example), a standing answer of the profile. It STOPS and
lists for him, without touching them:

- the file picker (he attaches the PDF himself),
- consent boxes (his Submit click on the form accepts them; they are listed on the Review 2 card),
- passwords, codes, CAPTCHA, account creation and sign-in walls,
- contact details for references, managers and other people,
- a required field without a decided answer, and an answer that the form would cut (longer than its limit),
- the final Submit. The filler never clicks a submit button: the one click helper refuses it.

After filling it reads every field back, takes full-page screenshots and writes `review2.json` into the private
data folder (`review2\\<job>\\`). The browser stays open for him unless told to close.

Boards: Greenhouse and Ashby (public forms, no sign-in), and Workday step by step up to its review page
(`workdayfill.py`; it stops at a sign-in or account wall). Other boards are refused.
"""

from __future__ import annotations

import json
import re
import sqlite3
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import fieldmap
from . import formanswers as fa
from .db import add_event

REVIEW2 = "review2"
PROFILE_DIR = "browser-profile"
READY_STAGE = "pdf approved"  # a real fill needs the approved PDF and answers
TIMEOUT = 6000  # ms for one widget action: a field that does not answer is left to him, not waited on
SUBMIT_WORDS = re.compile(r"(?i)\b(submit|send|apply|finish|complete)\b")


class FillError(Exception):
    pass


# --- which board, which page ------------------------------------------------------------------------

_GH = re.compile(r"greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)/jobs/(\d+)")
_GH_EMBED = re.compile(r"greenhouse\.io/embed/job_app\?(.+)")
_ASHBY = re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)/([0-9a-fA-F-]{36})")


def form_target(url: str, board_hint: str = "") -> tuple[str, str]:
    """(board, address of the form page) for a Greenhouse or Ashby link; FillError for other boards.

    `board_hint` is the board line of form.json, for example "Greenhouse (samsara)", when the link is a company page
    with gh_jid=."""
    from . import workdayfill

    if workdayfill.is_workday(url):
        return "workday", workdayfill.apply_url(url)
    if m := _ASHBY.search(url):
        return "ashby", f"https://jobs.ashbyhq.com/{m.group(1)}/{m.group(2)}/application"
    gh_board, gh_id = "", ""
    if m := _GH.search(url):
        gh_board, gh_id = m.group(1), m.group(2)
    elif m := _GH_EMBED.search(url):
        q = urllib.parse.parse_qs(m.group(1))
        gh_board, gh_id = (q.get("for") or [""])[0], (q.get("token") or [""])[0]
    else:
        gh_id = (urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("gh_jid") or [""])[0]
        if h := re.match(r"Greenhouse \(([A-Za-z0-9_-]+)\)", board_hint):
            gh_board = h.group(1)
    if gh_board and gh_id.isdigit():
        return "greenhouse", f"https://job-boards.greenhouse.io/embed/job_app?for={gh_board}&token={gh_id}"
    raise FillError("The form filler knows Greenhouse, Ashby and Workday forms only; this link is none of them (or the "
                    "board name is unknown): fill this form by hand.")


# --- what to fill -----------------------------------------------------------------------------------

@dataclass
class Planned:
    """A decided answer for one question of the form."""
    label: str
    kind: str
    value: str
    source: str  # approved, standing, bank
    limit: int = 0
    stop: str = ""  # why the filler leaves the field to him (file, consent, needs him)


def _key(label: str) -> str:
    return fa._norm(re.sub(r"\*", " ", label))


def plan_from_answers(answers: dict[str, Any], pdf: str) -> dict[str, Planned]:
    """The approved answers of Review 1, keyed by normalized label."""
    out: dict[str, Planned] = {}
    for f in answers.get("fields", []):
        label, kind, answer = str(f.get("field", "")), str(f.get("kind", "")), str(f.get("answer", ""))
        stop = ""
        if kind == "file" or answer.startswith("(file)"):
            stop, answer = "file picker: he attaches the file himself", (pdf if "resume" in label.lower() or
                                                                          "cv" in label.lower() else answer)
        elif f.get("needs_person"):
            stop = f"needs him: {f['needs_person']}"
        out[_key(label)] = Planned(label, kind, answer, "approved", int(f.get("limit") or 0), stop)
    return out


def plan_dry_run(form: fa.Form, conn: sqlite3.Connection, profile: dict[str, Any], now: datetime,
                 pdf: str) -> dict[str, Planned]:
    """For a dry run without an approved package: standing and bank answers only; a draft is not approved, so its
    field is left empty and listed."""
    rows, _, _ = fa.resolve(form, conn, profile, now, use_bank=True)
    out: dict[str, Planned] = {}
    for r in rows:
        f = r.field
        stop = ""
        value = r.answer
        if f.kind == "file":
            stop, value = "file picker: he attaches the file himself", (pdf if re.search(r"(?i)resume|cv", f.label) else "")
        elif r.needs:
            stop = f"needs him: {r.needs}"
        elif r.source not in ("standing", "rules", "bank"):
            stop = "no approved answer (dry run: drafts are not approved)" if f.required else ""
            value = ""
        out[_key(f.label)] = Planned(f.label, f.kind, value, r.source, f.limit, stop)
    return out


# --- the page side (a small interface, so the logic is testable without a browser) ----------------------

SCAN_JS = r"""
() => {
  const vis = el => { if (!el) return false; const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return (r.width > 0 || r.height > 0) && s.visibility !== 'hidden' && s.display !== 'none'; };
  const txt = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\s+/g, ' ').trim();
  let n = 0;
  const key = el => { if (!el.dataset.jaKey) el.dataset.jaKey = 'k' + (++n) + '-' + Math.random().toString(36).slice(2, 6); return el.dataset.jaKey; };
  const labelOf = el => {
    if (el.id) { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l && txt(l)) return txt(l); }
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = lb.split(/\s+/).map(i => txt(document.getElementById(i))).join(' ').trim(); if (t) return t; }
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label').trim();
    const wrap = el.closest('label'); if (wrap && txt(wrap)) return txt(wrap);
    return upLabel(el);
  };
  const upLabel = el => {  // the nearest label or legend of a container above the element
    let p = el.parentElement;
    for (let i = 0; p && i < 6; i++, p = p.parentElement) {
      const l = p.querySelector(':scope > label, :scope > legend, :scope > div > label');
      if (l && !l.contains(el) && txt(l)) return txt(l);
    }
    return '';
  };
  const isOption = l => { const f = l.getAttribute('for'); const t = f ? document.getElementById(f) : null;
    return !!(l.querySelector('input[type=radio], input[type=checkbox]') || (t && /radio|checkbox/i.test(t.type || ''))); };
  const groupLabel = el => {  // the question of a radio or checkbox group: not the label of one option
    let p = el.parentElement;
    for (let i = 0; p && i < 7; i++, p = p.parentElement) {
      const l = [...p.querySelectorAll(':scope > label, :scope > legend, :scope > div > label, :scope > span > label')]
        .find(x => !isOption(x) && txt(x));
      if (l) return txt(l);
    }
    return '';
  };
  const sectionOf = el => {
    const parts = [];
    for (let p = el.parentElement; p; p = p.parentElement) {
      if (p.tagName === 'FIELDSET') parts.push(txt(p.querySelector(':scope > legend')));
    }
    return parts.join(' ');
  };
  const attrsOf = el => ({section: sectionOf(el), name: el.getAttribute('name') || '', id: el.id || '', autocomplete: el.getAttribute('autocomplete') || '',
    aria: el.getAttribute('aria-label') || '', placeholder: el.getAttribute('placeholder') || '',
    automation: el.getAttribute('data-automation-id') || el.getAttribute('data-testid') || el.getAttribute('data-qa') || ''});
  const required = (el, label) => !!(el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(label));
  const out = [];
  const groups = {};
  for (const el of document.querySelectorAll('input, textarea, select')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (type !== 'file' && !vis(el) && !(type === 'checkbox' || type === 'radio')) continue;
    if (el.getAttribute('aria-hidden') === 'true' && type !== 'file') continue;  // a mirror input of a custom select
    if (el.tabIndex === -1 && (type === 'checkbox' || type === 'radio') && el.parentElement && el.parentElement.querySelector(':scope > button')) continue;  // the state box of Yes/No buttons
    if ((type === 'checkbox' || type === 'radio') && !vis(el) && !vis(el.closest('label') || el.parentElement)) continue;
    if (type === 'radio' || (type === 'checkbox' && el.name && document.querySelectorAll('input[type=checkbox][name="' + CSS.escape(el.name) + '"]').length > 1)) {
      const fs = el.closest('fieldset');
      const g = el.name || (fs ? key(fs) : key(el));
      if (!groups[g]) {
        const legend = fs ? txt(fs.querySelector('legend')) : '';
        const glabel = legend || groupLabel(el);
        groups[g] = {key: '', label: glabel, tag: 'group', type, required: /\*\s*$/.test(glabel),
                     options: [], value: '', maxlength: 0, ...attrsOf(el)};
        out.push(groups[g]);
      }
      const opt = labelOf(el);
      groups[g].options.push({key: key(el), label: opt, checked: el.checked});
      groups[g].required = groups[g].required || el.required;
      if (el.checked) groups[g].value = (groups[g].value ? groups[g].value + '; ' : '') + opt;
      continue;
    }
    let label = labelOf(el);
    if (type === 'file' && (!label || /^(attach|upload|browse|choose file)/i.test(label))) {  // the button text is no label
      const up = upLabel(el.closest('div') || el);
      label = up && !/^(attach|upload)/i.test(up) ? up : (el.id || el.name || 'file').replace(/[_-]+/g, ' ').replace(/^./, c => c.toUpperCase());
    }
    const role = el.getAttribute('role') || '';
    let value = el.value || '';
    let options = [];
    if (el.tagName === 'SELECT') { options = [...el.options].map(o => ({key: '', label: txt(o), checked: o.selected})).filter(o => o.label);
      value = el.selectedIndex >= 0 && el.value ? txt(el.options[el.selectedIndex]) : ''; }
    if (role === 'combobox') {  // react-select and similar: the chosen value is shown next to the input
      const box = el.closest('.select__control, [class*="__control"], [class*="-control"]') || el.closest('[class*="container"]') || el.parentElement;
      const chosen = [...box.querySelectorAll('[class*="single-value"], [class*="singleValue"], [class*="multi-value__label"], [class*="multiValue"] > div:first-child')];
      value = chosen.length ? chosen.map(txt).join('; ') : value;
    }
    if (type === 'checkbox') value = el.checked ? 'checked' : '';
    out.push({key: key(el), label, tag: el.tagName.toLowerCase(), type: role === 'combobox' ? 'combobox' : type,
              required: required(el, label), options, value, maxlength: el.maxLength > 0 ? el.maxLength : 0,
              accept: el.getAttribute('accept') || '', ...attrsOf(el)});
  }
  // Yes / No buttons (Ashby): a container with exactly the buttons Yes and No.
  for (const box of document.querySelectorAll('div, fieldset')) {
    const buttons = [...box.querySelectorAll(':scope > button')];
    if (buttons.length === 2 && buttons.map(b => txt(b)).join('/') === 'Yes/No' && vis(box)) {
      const label = upLabel(box);
      const chosen = buttons.find(b => b.getAttribute('aria-pressed') === 'true' || /active|selected/i.test(b.className));
      out.push({key: '', label, tag: 'buttons', type: 'yesno', required: /\*\s*$/.test(label),
                options: buttons.map(b => ({key: key(b), label: txt(b), checked: b === chosen})),
                value: chosen ? txt(chosen) : '', maxlength: 0});
    }
  }
  // Listbox buttons (Workday "Select One"): a button that opens a list of options.
  for (const b of document.querySelectorAll('button[aria-haspopup="listbox"]')) {
    if (!vis(b)) continue;
    const label = labelOf(b) || upLabel(b);
    const shown = txt(b);
    out.push({key: key(b), label: label.replace(/\s*Select One\s*/i, ' ').replace(/\s+Required$/i, ' *').trim(),
              tag: 'button', type: 'listbutton', required: b.getAttribute('aria-required') === 'true' || /\*|Required$/.test(label),
              options: [], value: /^select one$/i.test(shown) ? '' : shown, maxlength: 0, ...attrsOf(b)});
  }
  const buttons = [...document.querySelectorAll('button, input[type=submit], a[role=button]')].filter(vis)
    .filter(b => b.getAttribute('aria-haspopup') !== 'listbox')
    .map(b => ({key: key(b), text: txt(b) || b.value || '', type: (b.getAttribute('type') || '').toLowerCase(),
                automation: b.getAttribute('data-automation-id') || ''}));
  const active = document.querySelector('[data-automation-id="progressBarActiveStep"]');
  const headings = [...document.querySelectorAll('h1, h2, h3')].filter(vis).map(txt).filter(t => t);
  const blockers = [];
  if ([...document.querySelectorAll('input[type=password]')].some(vis)) blockers.push(['password', 'a password field']);
  for (const f of document.querySelectorAll('iframe')) {
    const src = f.getAttribute('src') || '';
    if (/recaptcha|hcaptcha|challenges\.cloudflare|turnstile|arkoselabs|funcaptcha/i.test(src))
      blockers.push([vis(f) && !/size=invisible/i.test(src) ? 'captcha' : 'captcha-on-submit', /recaptcha/i.test(src) ? 'reCAPTCHA' : /hcaptcha/i.test(src) ? 'hCaptcha' : 'a CAPTCHA']);
  }
  if (document.querySelector('.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]') && !blockers.some(b => b[0].startsWith('captcha')))
    blockers.push(['captcha-on-submit', 'a CAPTCHA (it may appear when the form is sent)']);
  const body = txt(document.body).slice(0, 20000);
  if (/create (an )?account|sign up to apply|create your (candidate )?profile/i.test(body) && blockers.some(b => b[0] === 'password'))
    blockers.push(['account', 'the site asks to create an account']);
  if (/verification code|one-time (pass)?code|enter the code we sent/i.test(body)) blockers.push(['code', 'a verification code']);
  const submits = [...document.querySelectorAll('button, input[type=submit]')].filter(b => vis(b) &&
     ((b.getAttribute('type') || '').toLowerCase() === 'submit' || /^(submit|apply|send)/i.test(txt(b) || b.value || '')))
     .map(b => txt(b) || b.value || 'Submit');
  return {fields: out, blockers, submits, buttons, headings, step: active ? txt(active) : '', url: location.href,
          title: document.title};
}
"""


class Page:
    """What the filler needs from a browser page. `PlaywrightPage` is the real one; tests give a fake."""

    def scan(self) -> dict[str, Any]: ...
    def fill(self, key: str, value: str) -> None: ...
    def select(self, key: str, option: str) -> None: ...
    def check(self, key: str) -> None: ...
    def click(self, key: str) -> None: ...
    def combobox_options(self, key: str, typed: str) -> list[str]: ...
    def combobox_choose(self, key: str, option: str) -> None: ...
    def screenshot(self, path: Path) -> None: ...


class PlaywrightPage(Page):
    def __init__(self, page: Any):
        self.page = page

    def _loc(self, key: str):
        return self.page.locator(f'[data-ja-key="{key}"]')

    def scan(self) -> dict[str, Any]:
        return self.page.evaluate(SCAN_JS)

    def fill(self, key: str, value: str) -> None:
        self._loc(key).fill(value, timeout=TIMEOUT)

    def select(self, key: str, option: str) -> None:
        self._loc(key).select_option(label=option, timeout=TIMEOUT)

    def check(self, key: str) -> None:
        loc = self._loc(key)
        try:
            loc.check(timeout=3000)
        except Exception:  # noqa: BLE001 - a styled box hides the input: its label takes the click
            loc.check(force=True, timeout=TIMEOUT)

    def click(self, key: str) -> None:
        loc = self._loc(key)
        info = loc.evaluate("b => [b.getAttribute('type') || '', (b.innerText || b.value || '').trim(), b.getAttribute('role') || '']")
        refuse_submit(*info)
        loc.click(timeout=TIMEOUT)

    def combobox_options(self, key: str, typed: str) -> list[str]:
        loc = self._loc(key)
        self.page.keyboard.press("Escape")  # no other menu stays open
        loc.click(timeout=TIMEOUT)
        if typed:
            loc.fill(typed, timeout=TIMEOUT)
        self.page.wait_for_timeout(1200 if typed else 500)
        texts = self._options(key).all_inner_texts()
        return [" ".join(t.split()) for t in texts if t.strip()]

    def _options(self, key: str):
        listbox = self._loc(key).get_attribute("aria-controls") or ""
        if listbox and self.page.locator(f'[id="{listbox}"]').count():
            return self.page.locator(f'[id="{listbox}"] [role=option]')
        return self.page.locator("[role=option]:visible")

    def combobox_choose(self, key: str, option: str) -> None:
        opts = self._options(key)
        for i in range(opts.count()):
            if " ".join(opts.nth(i).inner_text().split()) == option:
                opts.nth(i).click(timeout=TIMEOUT)
                return
        self.page.keyboard.press("Escape")
        raise FillError(f"option not found: {option}")

    def escape(self) -> None:
        self.page.keyboard.press("Escape")

    def next_step(self, key: str) -> None:
        """Workday: the one click that moves to the next step, only on a 'Save and Continue' / 'Next' button."""
        from .workdayfill import check_next

        loc = self._loc(key)
        type_, text = loc.evaluate("b => [b.getAttribute('type') || '', (b.innerText || b.value || '').trim()]")
        check_next(text, type_)
        loc.click(timeout=TIMEOUT)
        try:
            self.page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:  # noqa: BLE001 - a page that keeps a connection open is fine
            pass
        self.page.wait_for_timeout(1500)

    def screenshot(self, path: Path) -> None:
        self.page.screenshot(path=str(path), full_page=True)


def refuse_submit(type_: str, text: str, role: str = "") -> None:
    """The one guard of every click: never a submit button, never a button that sends the form."""
    if role == "option":
        return
    if type_.lower() == "submit" or (SUBMIT_WORDS.search(text or "") and text.strip().lower() not in ("yes", "no")):
        raise FillError(f"refused to click '{text or type_}': the final Submit is his click")


# --- filling -----------------------------------------------------------------------------------------

@dataclass
class FieldResult:
    label: str
    kind: str
    required: bool
    expected: str
    actual: str = ""
    source: str = ""
    status: str = ""  # filled, left, stopped, mismatch
    why: str = ""
    ref: str = ""  # the page key of the field, to read it back
    chosen: str = ""  # the option that the filler picked, when the field is a list


@dataclass
class Review2:
    job: str
    made_on: str
    board: str
    url: str
    dry_run: bool
    pdf: str
    fields: list[FieldResult] = field(default_factory=list)
    stops: list[dict[str, str]] = field(default_factory=list)
    consent: list[str] = field(default_factory=list)
    submit: str = ""
    screenshots: list[str] = field(default_factory=list)
    submitted: bool = False
    paths: dict[str, int] = field(default_factory=dict)  # fields filled per path: approved, standing, rules, bank
    steps: list[dict[str, Any]] = field(default_factory=list)  # Workday: one entry per step (name, filled, outcome)

    def count_paths(self) -> dict[str, int]:
        self.paths = {}
        for f in self.fields:
            if f.status == "filled":
                self.paths[f.source or "none"] = self.paths.get(f.source or "none", 0) + 1
        return self.paths

    def paths_text(self) -> str:
        names = {"approved": "approved answers", "standing": "standing answers (label rules)",
                 "rules": "the rule table (attributes)", "bank": "the answer bank"}
        filled = sum(self.paths.values())
        parts = [f"{n} by {names.get(k, k)}" for k, n in sorted(self.paths.items(), key=lambda x: -x[1])]
        return f"{filled} filled" + (f" ({', '.join(parts)})" if parts else "") + \
            f"; {sum(1 for f in self.fields if f.status != 'filled')} not filled"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["fields"] = [asdict(f) for f in self.fields]
        return d


_CONSENT = re.compile(r"(?i)\b(acknowledge|consent|i agree|agree to|certify|privacy (?:policy|notice)|processing of personal|"
                      r"terms and conditions|i understand|i confirm|confirm that|attest)\b")


def _scan_kind(q: dict[str, Any]) -> str:
    t = q.get("type", "")
    if t == "file":
        return "file"
    if t in ("textarea",):
        return "long"
    if t in ("select", "select-one", "combobox", "radio", "listbutton"):
        return "select"
    if t == "checkbox" and q.get("tag") == "group":
        return "multiselect"
    if t in ("checkbox", "yesno"):
        return "boolean"
    if t == "date":
        return "date"
    return "text"


def _match(label: str, plan: dict[str, Planned]) -> Planned | None:
    # Prefix and similarity matches can change the owner or meaning of a question.
    k = _key(label)
    return plan.get(k) if k and not fa.other_contact(k) else None


def _choose(options: list[str], value: str, kind: str = "select") -> str:
    """The option that says `value` (exact, then the matching rules of the standing answers)."""
    f = fa.Field(0, "", "", kind, False, tuple(options))
    chosen, flag = fa.pick_option(f, value)
    return "" if flag or chosen not in options else chosen


def fill_form(page: Page, plan: dict[str, Planned], profile: dict[str, Any], now: datetime, review: Review2,
              pause: Callable[[], None] = lambda: None) -> Review2:
    scan = page.scan()
    for kind, what in scan.get("blockers", []):
        if kind.startswith("captcha"):  # never solved by the filler; the fields around it can still be filled
            why = "it may appear when the form is sent: he solves it" if kind == "captcha-on-submit" else "he solves it"
            review.stops.append({"kind": "captcha", "label": what, "why": why})
        else:
            review.stops.append({"kind": kind, "label": what, "why": "the filler stops here: he does this himself"})
    if any(k in ("password", "account", "code") for k, _ in scan.get("blockers", [])):
        return review  # a sign-in wall, an account or a code: nothing is filled
    review.submit = " / ".join(dict.fromkeys(scan.get("submits", []))) or "Submit"
    first = len(review.fields)  # a multi-step form (Workday) calls this once per step: read back this step only
    for q in scan.get("fields", []):
        label = re.sub(r"\s*\*\s*$", "", q.get("label") or "").strip()
        kind = _scan_kind(q)
        options = [o["label"] for o in q.get("options", [])]
        ref = q.get("key") or (q.get("options") or [{}])[0].get("key", "")
        res = FieldResult(label or "(no label)", kind, bool(q.get("required")), "", ref=ref)
        review.fields.append(res)
        original = fieldmap.Attrs.of(q)
        if kind != "file" and fieldmap.other_contact(original):
            res.status, res.why = "stopped", "possible third-party details: complete this field manually"
            review.stops.append({"kind": "needs", "label": res.label, "why": res.why})
            continue
        p = _match(label, plan)
        if p is None:  # a question the saved form did not list: the profile answers it by rules, if it can
            st, source = profile_answer(q, label, kind, res.required, options, profile, now)
            if st is not None and kind == "file":
                p = Planned(label, kind, "", source, stop="file picker: he attaches the file himself")
            elif st is not None:
                p = Planned(label, kind, st.answer, source, stop=f"needs him: {st.needs}" if st.needs else "")
        if kind == "file":
            res.status, res.why = "stopped", "file picker: he attaches the file himself"
            res.expected = (p.value if p else "") or (review.pdf if re.search(r"(?i)resume|\bcv\b", label) else "")
            review.stops.append({"kind": "file", "label": res.label,
                                 "why": res.expected or "a file of your choice (none decided)"})
            continue
        if _CONSENT.search(label) and kind in ("boolean", "select", "multiselect"):
            res.status, res.why = "stopped", "consent: his Submit click accepts it; he ticks it himself"
            review.consent.append(label)
            review.stops.append({"kind": "consent", "label": res.label, "why": res.why})
            continue
        if p is None:
            res.status = "stopped" if res.required else "left"
            res.why = "required field without a decided answer" if res.required else "optional; no answer"
            if res.required:
                review.stops.append({"kind": "unknown", "label": res.label, "why": res.why})
            continue
        res.expected, res.source = p.value, p.source
        if p.stop:
            res.status, res.why = "stopped", p.stop
            review.stops.append({"kind": "needs", "label": res.label, "why": p.stop})
            continue
        if not p.value:
            res.status, res.why = "left", "empty by decision"
            continue
        limit = q.get("maxlength") or p.limit
        if limit and len(p.value) > limit:
            res.status, res.why = "stopped", f"{len(p.value)} characters; the field takes {limit}"
            review.stops.append({"kind": "limit", "label": res.label, "why": res.why})
            continue
        try:
            res.chosen = _act(page, q, kind, p.value, options) or ""
            res.status = "filled"
        except FillError as e:
            res.status, res.why = "stopped", str(e)
            review.stops.append({"kind": "widget", "label": res.label, "why": str(e)})
        except Exception as e:  # noqa: BLE001 - the page changed under the filler (a re-render): scan again, once
            matches = [x for x in page.scan().get("fields", [])
                       if fieldmap.Attrs.of(x) == original and _scan_kind(x) == kind]
            again = matches[0] if len(matches) == 1 else None
            try:
                if again is None:
                    raise
                res.chosen = _act(page, again, kind, p.value, [o["label"] for o in again.get("options", [])]) or ""
                res.status, res.ref = "filled", again.get("key") or res.ref
            except Exception as e2:  # noqa: BLE001
                res.status, res.why = "stopped", f"the field did not take the value ({type(e2).__name__})"
                review.stops.append({"kind": "widget", "label": res.label, "why": res.why})
        pause()
    # read back what the page shows now
    after = {}
    for q in page.scan().get("fields", []):
        after[q.get("key") or (q.get("options") or [{}])[0].get("key", "")] = q
    for res in review.fields[first:]:
        q = after.get(res.ref)
        res.actual = q.get("value", "") if q else res.actual
        if res.status == "filled" and not (_same(res.expected, res.actual, res.kind)
                                           or res.chosen and _same(res.chosen, res.actual, res.kind)
                                           or res.chosen and res.actual and " ".join(res.actual.split()) in " ".join(res.chosen.split())):
            res.status, res.why = "mismatch", f"the page shows '{res.actual[:80]}'"
    review.count_paths()
    return review


def profile_answer(q: dict[str, Any], label: str, kind: str, required: bool, options: list[str], profile: dict[str, Any],
                   now: datetime) -> tuple[fa.Standing | None, str]:
    """(answer, path) for a field without an approved answer, no model: the standing answers read the label, the rule
    table reads the attributes (autocomplete, name, id, automation id, aria-label, placeholder). An autocomplete token
    is the most precise, so it goes first; otherwise the label rules first and the attributes after."""
    f = fa.Field(0, label, q.get("type", ""), kind, required, tuple(options))
    attrs = fieldmap.Attrs.of({**q, "label": label})
    if kind != "file" and fieldmap.other_contact(attrs):
        return None, ""
    found = fieldmap.classify(attrs, kind) if kind != "file" else None
    if found and found[1] == "autocomplete":
        st = fieldmap.answer(found[0], found[1], f, profile, now)
        if st is not None:
            return st, "rules"
    st = fa.standing_answer(f, profile, now) if label else None
    if st is not None:
        return st, "standing"
    if found:
        st = fieldmap.answer(found[0], found[1], f, profile, now)
        if st is not None:
            return st, "rules"
    return None, ""


def _same(expected: str, actual: str, kind: str) -> bool:
    e, a = " ".join(expected.split()).lower(), " ".join(actual.split()).lower()
    if kind == "boolean" and a in ("checked", "yes") and e in ("yes", "checked"):
        return True
    return bool(a) and (e == a or e in a or (kind in ("select", "multiselect", "location") and a.startswith(e[:12])))


def _act(page: Page, q: dict[str, Any], kind: str, value: str, options: list[str]) -> str | None:
    """Put the value into the field. Returns the option chosen for a list field."""
    t = q.get("type", "")
    key = q.get("key", "")
    if t in ("text", "email", "tel", "url", "number", "textarea", "input", "date") or (t == "" and key):
        page.fill(key, value)
        return
    if t in ("select", "select-one"):
        option = _choose(options, value) or value
        if option not in options:
            raise FillError(f"no option says '{value}'")
        page.select(key, option)
        return option
    if t == "combobox":
        place = re.search(r"(?i)\b(location|city)\b", q.get("label", "")) and "," in value
        typed = value.split(",")[0].strip() if place else (value if kind != "select" or len(value) > 3 else "")
        found = page.combobox_options(key, "")
        option = _choose(found, value) if found else ""
        if not option:
            found = page.combobox_options(key, typed[:40])
            option = _choose(found, value) or next((o for o in found if o.lower().startswith(value.lower()[:20])), "")
            if not option and place:  # "Ottawa, Ontario, Canada" -> "Ottawa, Ontario, Canada" or "Ottawa, ON, Canada"
                parts = [x.strip().lower() for x in value.split(",")]
                option = next((o for o in found if o.lower().startswith(parts[0]) and parts[-1] in o.lower()), "")
        if not option:
            if hasattr(page, "escape"):
                page.escape()
            raise FillError(f"no option says '{value}'" + (f" (options: {', '.join(found[:6])})" if found else ""))
        page.combobox_choose(key, option)
        return option
    if t == "listbutton":  # a button that opens a list (Workday "Select One"): open it, read the options, pick one
        found = page.combobox_options(key, "")
        option = _choose(found, value) or next((o for o in found if o.lower() == value.lower()), "")
        if not option:
            if hasattr(page, "escape"):
                page.escape()
            raise FillError(f"no option says '{value}'" + (f" (options: {', '.join(found[:6])})" if found else ""))
        page.combobox_choose(key, option)
        return option
    if t in ("radio", "yesno"):
        option = _choose(options, value)
        if not option:
            raise FillError(f"no option says '{value}'")
        target = next(o for o in q["options"] if o["label"] == option)
        (page.click if t == "yesno" else page.check)(target["key"])
        return option
    if t == "checkbox" and q.get("tag") == "group":
        wanted = [w.strip() for w in re.split(r";|,", value) if w.strip()]
        for w in wanted:
            option = _choose(options, w, "multiselect")
            if not option:
                raise FillError(f"no option says '{w}'")
            page.check(next(o for o in q["options"] if o["label"] == option)["key"])
        return
    if t == "checkbox":
        if value.strip().lower() in ("yes", "true", "checked"):
            page.check(key)
        return
    raise FillError(f"unknown kind of field ({t})")


# --- running ------------------------------------------------------------------------------------------

def review_dir(data_dir: Path, app_id: str) -> Path:
    return Path(data_dir) / REVIEW2 / app_id


def save_review(data_dir: Path, review: Review2) -> Path:
    folder = review_dir(data_dir, review.job)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "review2.json"
    path.write_bytes((json.dumps(review.to_dict(), indent=2, ensure_ascii=True) + "\n").encode("utf-8"))
    return path


def load_review(data_dir: Path, app_id: str) -> dict[str, Any] | None:
    path = review_dir(data_dir, app_id) / "review2.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def prepare_plan(conn: sqlite3.Connection, folder: Path, app_id: str, profile: dict[str, Any], now: datetime,
                 dry_run: bool) -> tuple[str, str, str, dict[str, Planned]]:
    """(board, form page, PDF to attach, plan). A real fill needs stage 'pdf approved' and approved answers."""
    row = conn.execute("SELECT stage FROM applications WHERE id = ?", (app_id,)).fetchone()
    stage = row["stage"] if row else ""
    form_path, answers_path = folder / "form.json", folder / "answers.json"
    form = fa.form_from_dict(json.loads(form_path.read_text(encoding="utf-8-sig"))) if form_path.is_file() else None
    answers = json.loads(answers_path.read_text(encoding="utf-8-sig")) if answers_path.is_file() else {}
    posting = fa._read(folder / "posting.md")
    url = (form.page if form and form.page else "") or fa.posting_url(posting)
    board, page_url = form_target(url, form.board if form else "")
    pdfs = sorted(folder.glob("*.pdf"))
    pdf = str(pdfs[0]) if pdfs else ""
    if dry_run and board == "workday":
        raise FillError("Workday dry runs are disabled because Save and Continue can persist a draft.")
    if dry_run:
        if form is None or not form.fields:  # read it now (the form tool of the workspace; no model call)
            root = folder.parent.parent.parent
            try:
                form, _ = fa.load_form(folder, root, url, "", now, fa.board_runner(folder))
            except fa.AnswersError as e:
                raise FillError(f"The form could not be read: {e}") from None
        if not form.fields:
            raise FillError(f"The form has no readable fields: {form.todo or 'unknown board'}")
        return board, page_url, pdf, plan_dry_run(form, conn, profile, now, pdf)
    if stage != READY_STAGE:
        raise FillError(f"{app_id} is at stage '{stage or 'none'}': the form is filled only after the PDF is approved "
                        f"(stage '{READY_STAGE}').")
    if answers.get("approved") is not True:
        raise FillError("answers.json is not approved: approve Review 1 first.")
    if not pdf:
        raise FillError("No final PDF in the job folder.")
    return board, page_url, pdf, plan_from_answers(answers, pdf)


def run_fill(conn: sqlite3.Connection, data_dir: Path, folder: Path, app_id: str, profile: dict[str, Any], *,
             dry_run: bool = False, keep_open: bool = True, headless: bool = False, now: datetime | None = None,
             open_page: Callable[..., Any] | None = None, log: Callable[[str], None] = print) -> tuple[Review2, Path]:
    """Fill the form of one job up to Review 2. Never submits."""
    now = now or datetime.now()
    board, page_url, pdf, plan = prepare_plan(conn, folder, app_id, profile, now, dry_run)
    review = Review2(app_id, f"{now:%Y-%m-%d %H:%M}", board, page_url, dry_run, pdf)
    out = review_dir(data_dir, app_id)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("page-*.png"):
        old.unlink()
    with (open_page or open_browser)(data_dir, page_url, headless=headless, keep_open=keep_open, log=log) as page:
        if board == "workday":
            from .workdayfill import fill_workday

            def shot(n: int) -> None:
                path = out / f"page-{n}.png"
                page.screenshot(path)
                review.screenshots.append(str(path))

            fill_workday(page, plan, profile, now, review, shot=shot)
            for s in review.steps:
                log(f"step '{s['step']}': {s['filled']} filled, {s['outcome']}")
        else:
            fill_form(page, plan, profile, now, review)
            shot_path = out / "page-1.png"
            page.screenshot(shot_path)
            review.screenshots.append(str(shot_path))
        path = save_review(data_dir, review)
        known = conn.execute("SELECT 1 FROM applications WHERE id = ?", (app_id,)).fetchone()
        with conn:
            if known:
                add_event(conn, app_id, "review2", f"{'dry run; ' if dry_run else ''}{review.paths_text()}, "
                                                   f"{len(review.stops)} stops")
        log(f"Review 2 ready: {path}")
        log(f"Fields: {review.paths_text()}. No model call while filling.")
        for s in review.stops:
            log(f"STOP ({s['kind']}): {s['label']}: {s['why']}")
        log(f"The final Submit ('{review.submit}') is his click. The filler never clicks it.")
    return review, path


class open_browser:
    """His installed Chrome with the dedicated profile of the private data folder (no browser download)."""

    def __init__(self, data_dir: Path, url: str, *, headless: bool = False, keep_open: bool = True,
                 log: Callable[[str], None] = print):
        self.data_dir, self.url, self.headless, self.keep_open, self.log = Path(data_dir), url, headless, keep_open, log

    def __enter__(self) -> PlaywrightPage:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise FillError("Playwright is not installed: pip install \"gigflow[fill]\" (no browser download: "
                            "it drives the installed Chrome).") from None
        self._pw = sync_playwright().start()
        profile = self.data_dir / PROFILE_DIR
        profile.mkdir(parents=True, exist_ok=True)
        self._ctx = self._pw.chromium.launch_persistent_context(
            str(profile), channel="chrome", headless=self.headless, viewport={"width": 1280, "height": 900},
            accept_downloads=False)
        page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        page.goto(self.url, wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:  # noqa: BLE001 - a page that keeps a connection open is fine
            pass
        self.page = page
        return PlaywrightPage(page)

    def __exit__(self, *exc: Any) -> None:
        try:
            if self.keep_open and not exc[0]:
                self.log("The browser stays open: attach the PDF, tick the consent boxes, check every field, "
                         "and click Submit yourself. Close the window when you are done.")
                self.page.wait_for_event("close", timeout=0)
        except Exception:  # noqa: BLE001 - he closed the browser
            pass
        finally:
            try:
                self._ctx.close()
            finally:
                self._pw.stop()
