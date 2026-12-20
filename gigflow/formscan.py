"""Read the fields of a saved form page without a browser: the same shape as the scan of `fill.SCAN_JS`.

For tests on recorded pages (made-up companies) and for a quick look at a saved page. It knows plain HTML only:
no script runs, no style hides anything (except `hidden`, `type=hidden`, `aria-hidden` and inline `display:none`).
A listbox button (Workday "Select One") shows its options only when clicked; a recorded fixture lists them in a
`data-options="A|B"` attribute, given as `popup`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


@dataclass
class Node:
    tag: str
    attrs: dict[str, str]
    parent: "Node | None" = None
    children: list["Node | str"] = field(default_factory=list)

    def text(self) -> str:
        parts: list[str] = []
        for c in self.children:
            if isinstance(c, str):
                parts.append(c)
            elif c.tag not in ("script", "style", "select", "option"):
                parts.append(c.text())
        return " ".join(" ".join(parts).split())

    def walk(self):
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.walk()

    def hidden(self) -> bool:
        node: Node | None = self
        while node is not None:
            a = node.attrs
            if "hidden" in a or a.get("aria-hidden") == "true" or re.search(r"display\s*:\s*none", a.get("style", "")):
                return True
            node = node.parent
        return False


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.cur)
        self.cur.children.append(node)
        if tag not in VOID:
            self.cur = node

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, {k: (v if v is not None else "") for k, v in attrs}, self.cur))

    def handle_endtag(self, tag):
        node = self.cur
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self.cur = node.parent

    def handle_data(self, data):
        if data.strip():
            self.cur.children.append(data)


def parse(page: str) -> Node:
    b = _Builder()
    b.feed(page)
    return b.root


def _label(el: Node, root: Node, by_id: dict[str, Node]) -> str:
    a = el.attrs
    if a.get("id"):
        for n in root.walk():
            if n.tag == "label" and n.attrs.get("for") == a["id"] and n.text():
                return n.text()
    if a.get("aria-labelledby"):
        t = " ".join(by_id[i].text() for i in a["aria-labelledby"].split() if i in by_id).strip()
        if t:
            return t
    if a.get("aria-label"):
        return a["aria-label"].strip()
    p = el.parent
    while p is not None:
        if p.tag == "label" and p.text():
            return p.text()
        p = p.parent
    return ""


def _attrs(el: Node) -> dict[str, str]:
    a = el.attrs
    sections = []
    parent = el.parent
    while parent:
        if parent.tag == "fieldset":
            sections.extend(c.text() for c in parent.children if isinstance(c, Node) and c.tag == "legend")
        parent = parent.parent
    return {"section": " ".join(sections), "name": a.get("name", ""), "id": a.get("id", ""), "autocomplete": a.get("autocomplete", ""),
            "aria": a.get("aria-label", ""), "placeholder": a.get("placeholder", ""),
            "automation": a.get("data-automation-id", "") or a.get("data-testid", "") or a.get("data-qa", "")}


def scan_html(page: str) -> dict[str, Any]:
    """{fields, blockers, submits, buttons, headings}: fields as `fill.SCAN_JS` gives them, keys `k1`, `k2` ..."""
    root = parse(page)
    by_id = {n.attrs["id"]: n for n in root.walk() if n.attrs.get("id")}
    fields: list[dict[str, Any]] = []
    groups: dict[str, dict[str, Any]] = {}
    n = 0
    for el in root.walk():
        if el.tag not in ("input", "textarea", "select") or el.hidden():
            continue
        type_ = (el.attrs.get("type") or el.tag).lower()
        if type_ in ("hidden", "submit", "button", "image", "reset", "search"):
            continue
        n += 1
        key = f"k{n}"
        label = _label(el, root, by_id)
        required = "required" in el.attrs or el.attrs.get("aria-required") == "true" or label.rstrip().endswith("*")
        if type_ == "radio" or (type_ == "checkbox" and el.attrs.get("name") and sum(
                1 for x in root.walk() if x.tag == "input" and x.attrs.get("name") == el.attrs["name"]) > 1):
            name = el.attrs.get("name") or key
            if name not in groups:
                fs, legend = el.parent, ""
                while fs is not None and fs.tag != "fieldset":
                    fs = fs.parent
                if fs is not None:
                    legend = next((x.text() for x in fs.walk() if x.tag == "legend"), "")
                groups[name] = {"key": "", "label": legend, "tag": "group", "type": type_, "required": False,
                                "options": [], "value": "", "maxlength": 0, **_attrs(el)}
                fields.append(groups[name])
            g = groups[name]
            g["options"].append({"key": key, "label": label, "checked": "checked" in el.attrs})
            g["required"] = g["required"] or required
            continue
        value = el.attrs.get("value", "")
        options: list[dict[str, Any]] = []
        if el.tag == "select":
            options = [{"key": "", "label": o.text(), "checked": "selected" in o.attrs} for o in el.walk()
                       if o.tag == "option" and o.text()]
            value = next((o["label"] for o in options if o["checked"] and o["label"]), "")
            type_ = "select-one"
        elif el.tag == "textarea":
            value = el.text()
        if el.attrs.get("role") == "combobox":
            type_ = "combobox"
        if type_ == "checkbox":
            value = "checked" if "checked" in el.attrs else ""
        fields.append({"key": key, "label": label, "tag": el.tag, "type": type_, "required": required,
                       "options": options, "value": value, "maxlength": int(el.attrs.get("maxlength") or 0),
                       "accept": el.attrs.get("accept", ""), **_attrs(el)})
    for b in root.walk():  # listbox buttons (Workday "Select One")
        if b.tag != "button" or b.attrs.get("aria-haspopup") != "listbox" or b.hidden():
            continue
        n += 1
        label = _label(b, root, by_id)
        shown = b.text()
        fields.append({"key": f"k{n}", "label": re.sub(r"\s+Required$", " *", re.sub(r"\s*Select One\s*", " ", label).strip()), "tag": "button",
                       "type": "listbutton", "required": b.attrs.get("aria-required") == "true" or "*" in label,
                       "options": [], "value": "" if shown.lower() == "select one" else shown, "maxlength": 0,
                       "popup": [x for x in b.attrs.get("data-options", "").split("|") if x], **_attrs(b)})
    body = root.text()[:20000]
    blockers: list[list[str]] = []
    if any(x.tag == "input" and (x.attrs.get("type") or "").lower() == "password" and not x.hidden() for x in root.walk()):
        blockers.append(["password", "a password field"])
    if re.search(r"(?i)create (an )?account|sign up to apply|create your (candidate )?profile", body) and blockers:
        blockers.append(["account", "the site asks to create an account"])
    if re.search(r"(?i)verification code|one-time (pass)?code|enter the code we sent", body):
        blockers.append(["code", "a verification code"])
    buttons = []
    for b in root.walk():
        if (b.tag == "button" and b.attrs.get("aria-haspopup") != "listbox" or b.tag == "input"
                and (b.attrs.get("type") or "") == "submit") and not b.hidden():
            n += 1
            buttons.append({"key": f"k{n}", "text": b.text() or b.attrs.get("value", ""),
                            "type": (b.attrs.get("type") or "").lower(), "automation": b.attrs.get("data-automation-id", "")})
    submits = [b["text"] or "Submit" for b in buttons
               if b["type"] == "submit" or re.match(r"(?i)(submit|apply|send)", b["text"] or "")]
    headings = [h.text() for h in root.walk() if h.tag in ("h1", "h2", "h3") and h.text() and not h.hidden()]
    active = next((x.text() for x in root.walk() if x.attrs.get("data-automation-id") == "progressBarActiveStep"), "")
    return {"fields": fields, "blockers": blockers, "submits": submits, "buttons": buttons, "headings": headings,
            "step": active, "url": "", "title": next((t.text() for t in root.walk() if t.tag == "title"), "")}
