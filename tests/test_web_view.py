"""The wording of the dashboard: one stage map, plain source names, the build line, dropped changes."""

from datetime import date

import pytest

from gigflow.db import STAGES
from gigflow.web import view


@pytest.mark.parametrize("stage, kw, label", [
    ("intake", {}, "Preparing"),
    ("analysis", {}, "Preparing"),
    ("proposal sent", {}, "Review changes"),
    ("proposal approved", {}, "Building PDF"),
    ("pdf sent", {}, "Check final PDF"),
    ("pdf approved", {}, "Fill the form"),
    ("pdf approved", {"review2": True}, "Check filled form"),
    ("applied", {}, "Applied"),
    ("closed", {"skipped": True}, "Skipped"),
    ("closed", {}, "Closed"),
])
def test_stage_label(stage, kw, label):
    assert view.stage_label(stage, **kw) == label


def test_every_stage_has_a_plain_name():
    assert set(STAGES) <= set(view.STAGE_LABELS)
    assert all(label[0].isupper() and "sent" not in label for label in view.STAGE_LABELS.values())


@pytest.mark.parametrize("stage, kw, step, tone, group", [
    ("proposal sent", {"has_package": True, "changes": 2}, "Review 2 changes", "attention", "needs"),
    ("proposal sent", {"has_package": True, "changes": 1, "open_answers": 1}, "Review 1 change · 1 answer needs you",
     "attention", "needs"),
    ("proposal sent", {"has_package": True, "eligible": False}, "Not eligible: skip it", "blocked", "needs"),
    ("proposal sent", {}, "Preparing", "neutral", "progress"),
    ("pdf sent", {}, "Check final PDF", "attention", "needs"),
    ("pdf approved", {}, "Fill the form on your computer", "neutral", "progress"),
    ("pdf approved", {"review2": {"submitted": False}}, "Check filled form", "attention", "needs"),
    ("pdf approved", {"review2": {"dry_run": True}}, "Fill the form on your computer", "neutral", "progress"),
    ("intake", {"needs_text": True}, "Paste the posting text", "attention", "needs"),
    ("analysis", {}, "Preparing", "neutral", "progress"),
    ("applied", {}, "Applied", "neutral", "applied"),
    ("applied", {"follow_up": "2026-12-27", "today": date(2026, 12, 20)}, "Follow up Dec 27", "neutral", "applied"),
    ("applied", {"follow_up": "2026-12-20", "today": date(2026, 12, 20)}, "Follow up Dec 20", "attention", "needs"),
    ("applied", {"follow_up": "2026-12-01", "today": date(2026, 12, 20)}, "Follow up Dec 1", "attention", "needs"),
    ("interview", {}, "Interview", "ok", "applied"),
    ("interview", {"follow_up": "2026-12-27", "today": date(2026, 12, 20)}, "Interview", "ok", "applied"),
    ("offer", {"follow_up": "2026-12-19", "today": date(2026, 12, 20)}, "Follow up Dec 19", "attention", "needs"),
    ("rejected", {"follow_up": "2026-12-19", "today": date(2026, 12, 20)}, "Rejected", "neutral", "archived"),
    ("withdrawn", {}, "Withdrawn", "neutral", "archived"),
    ("closed", {"skipped": True}, "Skipped", "neutral", "archived"),
    ("closed", {"result": "not eligible"}, "Closed: not eligible", "neutral", "archived"),
])
def test_status_says_the_next_step_and_the_group(stage, kw, step, tone, group):
    s = view.status(stage, **kw)
    assert (s["step"], s["tone"], s["group"]) == (step, tone, group)
    assert s["tone"] in view.TONES and s["group"] in dict(view.GROUPS)


def test_age():
    today = date(2026, 12, 20)
    assert view.age("2026-12-20T08:00:00", today) == "today"
    assert view.age("2026-12-17T23:59:59", today) == "3 d"
    assert view.age("2026-11-01T00:00:00", today) == "7 w"
    assert view.age("not a date", today) == ""


@pytest.mark.parametrize("code, label", [
    ("R1", "Approved resume line"), ("PL4", "Point library"), ("A2-03", "Fact bank"), ("FB-B", "Fact bank"),
    ("profile:salary.required_field", "Your profile: salary"), ("profile:contact.full_name", "Your profile: contact"),
    ("standing", "From your profile"), ("draft", "Written by GigFlow"), ("bank", "Answer bank"),
    ("C:Compose", "Skill list: Compose"), ("BASE", "Your base resume"), ("something-else", "something-else"),
])
def test_source_label(code, label):
    assert view.source_label(code) == label


def test_source_pills_merge_names_and_keep_the_ids_for_the_title():
    assert view.source_pills(["A2-03", "FB-B", "R1"]) == [
        {"label": "Fact bank", "codes": "A2-03, FB-B"}, {"label": "Approved resume line", "codes": "R1"}]


def test_build_summary():
    b = {"ready": True, "pages": "1 (limit 1)", "free_pt": 24.5, "checks_pass": 27, "checks_fail": 0,
         "first_job_points": 4}
    s = view.build_summary(b)
    assert s["headline"] == "Fits on 1 page · all 27 checks pass"
    assert "Free space at the bottom: 24.5 pt" in s["details"] and "Points in the first job: 4" in s["details"]
    assert view.build_summary(b | {"checks_fail": 2})["headline"] == "Fits on 1 page · 27 checks pass, 2 fail"
    assert view.build_summary(b | {"ready": False})["headline"] == "Does not fit yet"
    assert view.build_summary(None) is None


def test_rejected_text_is_plain():
    assert view.rejected_text({"kind": "replace", "where": "Summary", "rejected": ["cites R99, which was not retrieved"]}) \
        == "Dropped a summary edit: its source could not be found"
    assert view.rejected_text({"kind": "replace", "where": "Point 5",
                               "rejected": ["source id not in the kit: R9", "needs confirmation before adding Rust"]}) \
        == "Dropped an edit to Point 5: its source could not be found; Rust needs your confirmation first"
    assert view.rejected_text({"kind": "move", "where": "", "rejected": ["something new"]}) == "Dropped a move: something new"


def test_keyword_summary():
    rows = [{"class": c} for c in "AAABCCD"]
    assert view.keyword_summary(rows) == "4 of 7 on your resume · 2 backed by your kit · 1 to confirm"
    assert view.keyword_summary([{"class": "A"}]) == "1 of 1 on your resume"
    assert view.keyword_summary([]) == ""


def test_needs_list_shows_each_item_once():
    card = {
        "open_answers": [{"n": 4, "field": "What salary do you expect?", "reason": "a salary is required"}],
        "keywords": [{"item": "Kotlin", "class": "A"}, {"item": "Video playback (ExoPlayer)", "class": "D"}],
        "gaps": ["ExoPlayer", "Terraform"],
        "question": "Have you worked with video playback on Android?",
    }
    items = view.needs_list(card)
    assert [(i["kind"], i["title"]) for i in items] == [
        ("answer", "What salary do you expect?"), ("keyword", "Video playback (ExoPlayer)"), ("gap", "Terraform")]
    assert items[1]["text"] == "Have you worked with video playback on Android?"  # the question joins its keyword


def test_needs_list_keeps_a_question_that_matches_nothing():
    items = view.needs_list({"question": "Did you measure start-up time?", "gaps": ["GraphQL"]})
    assert [i["kind"] for i in items] == ["gap", "question"]
