"""Workable, Recruitee, BambooHR and Rippling sources and their discovery-file keys. No network: the answers are
fixture files in `tests/fixtures/boards/`, shaped like the boards' recorded answers (made-up companies and ids)."""

import json
from datetime import date
from pathlib import Path

import pytest

from gigflow import discover, liveness
from gigflow.sources import Target, bamboohr, read_target, recruitee, rippling, workable

from test_sources_more import fetcher

FIXTURES = Path(__file__).parent / "fixtures" / "boards"
TODAY = date(2030, 5, 20)

WORKABLE = "https://apply.workable.com/api/v1/widget/accounts/acmeco?details=true"
RECRUITEE = "https://acmeco.recruitee.com/api/offers/"
BAMBOO = "https://acmeco.bamboohr.com/careers"
RIPPLING = "https://api.rippling.com/platform/api/ats/v1/board/acmeco/jobs"
RIP_ANDROID = "11111111-2222-4333-8444-555555555551"
RIP_AI = "11111111-2222-4333-8444-555555555553"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# --- Workable -----------------------------------------------------------------------------

def test_workable_reads_every_post_with_text():
    found = workable(fetcher({WORKABLE: fixture("workable-widget.json")}), "acmeco")
    assert [x.job_id for x in found] == ["A1B2C3D4E5", "F6G7H8J9K0"]
    android, office = found
    assert android.source == "workable" and android.company == "Acme Co" and android.title == "Android Engineer"
    assert android.locations == ("Toronto, Ontario, Canada", "Ottawa, Ontario, Canada", "Remote") and android.remote
    assert android.posted == "2030-05-02" and android.employment == "Full-time" and "Kotlin" in android.text
    assert android.url == "https://apply.workable.com/j/A1B2C3D4E5" and android.key == "workable:acmeco:A1B2C3D4E5"
    assert office.title == "Office Manager" and office.location == "London, England, United Kingdom" and not office.remote
    assert office.posted == "2030-04-20" and office.url == "https://apply.workable.com/acmeco/j/F6G7H8J9K0/"


def test_workable_company_name_from_the_discovery_file_wins():
    [first, _] = workable(fetcher({WORKABLE: fixture("workable-widget.json")}), "acmeco", "Acme")
    assert first.company == "Acme"


# --- Recruitee ----------------------------------------------------------------------------

def test_recruitee_reads_published_offers_with_pay_and_closing_day():
    found = recruitee(fetcher({RECRUITEE: fixture("recruitee-offers.json")}), "acmeco")
    assert [x.job_id for x in found] == ["4400101", "4400102"]  # the draft is left out
    android, lead = found
    assert android.company == "Acme Co B.V." and android.remote and android.location == "Toronto, Ontario, Canada; Remote"
    assert android.posted == "2030-05-04" and android.expires == "2030-07-01" and android.employment == "fulltime permanent"
    assert android.text.startswith("Compensation: 90000-120000 CAD year") and "Jetpack Compose" in android.text
    assert android.url == "https://acmeco.recruitee.com/o/android-developer"
    assert lead.location == "Utrecht, Netherlands" and not lead.remote and not lead.text.startswith("Compensation")
    assert lead.url == "https://acmeco.recruitee.com/o/warehouse-lead" and lead.expires == ""


def test_recruitee_closing_day_in_the_past_is_expired():
    [android, _] = recruitee(fetcher({RECRUITEE: fixture("recruitee-offers.json")}), "acmeco")
    assert liveness.check(None, android, date(2030, 7, 2)) == (False, "its closing date (2030-07-01) has passed")
    assert liveness.check(None, android, TODAY) == (True, "on its board in this run")


def test_recruitee_board_must_be_a_host_label():
    with pytest.raises(ValueError):
        recruitee(fetcher({}), "evil.example/x")


# --- BambooHR -----------------------------------------------------------------------------

def test_bamboohr_lists_and_reads_only_wanted_posts():
    pages = {f"{BAMBOO}/list": fixture("bamboohr-list.json"), f"{BAMBOO}/116/detail": fixture("bamboohr-detail-116.json"),
             f"{BAMBOO}/118/detail": 410}
    f = fetcher(pages)
    found = bamboohr(f, "acmeco", "Acme Co", want=lambda t: "Developer" in t or "AI" in t)
    assert [x.job_id for x in found] == ["116", "117", "118"]
    android, sales, ai = found
    assert android.title == "Android Developer" and android.url == f"{BAMBOO}/116" and android.posted == "2030-05-06"
    assert android.location == "Kanata, Ontario, Canada" and "Kotlin" in android.text and "& Compose" in android.text
    assert "Compensation: CAD 100,000 - 120,000" in android.text and android.employment == "Full-Time Permanent"
    assert not android.closed and not android.remote
    assert sales.remote and sales.location == "Ottawa, Ontario, Canada; Remote" and sales.text == ""
    assert ai.closed == "BambooHR job page: 404" and ai.employment == "Contract"
    assert f"{BAMBOO}/117/detail" not in [c[1] for c in f.opener.calls]


def test_bamboohr_opening_that_is_not_open_is_closed():
    detail = fixture("bamboohr-detail-116.json")
    detail["result"]["jobOpening"]["jobOpeningStatus"] = "Filled"
    pages = {f"{BAMBOO}/list": {"result": [fixture("bamboohr-list.json")["result"][0]]}, f"{BAMBOO}/116/detail": detail}
    [post] = bamboohr(fetcher(pages), "acmeco", want=lambda t: True)
    assert post.closed == "BambooHR: the opening is filled" and post.company == "acmeco"
    assert liveness.check(None, post, TODAY) == (False, "BambooHR: the opening is filled")


def test_bamboohr_unreadable_detail_keeps_the_list_data():
    pages = {f"{BAMBOO}/list": {"result": [fixture("bamboohr-list.json")["result"][0]]}, f"{BAMBOO}/116/detail": {"meta": {}}}
    [post] = bamboohr(fetcher(pages), "acmeco", want=lambda t: True)
    assert post.title == "Android Developer" and post.text == "" and post.location == "Kanata, Ontario" and not post.closed


# --- Rippling -----------------------------------------------------------------------------

def test_rippling_lists_and_reads_only_wanted_posts():
    pages = {RIPPLING: fixture("rippling-jobs.json"), f"{RIPPLING}/{RIP_ANDROID}": fixture("rippling-detail.json")}
    f = fetcher(pages)
    found = rippling(f, "acmeco", want=lambda t: "Engineer" in t)
    assert [x.title for x in found] == ["Senior Android Engineer", "Customer Success Manager", "AI Engineer"]
    android, csm, ai = found
    assert android.company == "Acme Co Inc." and android.posted == "2030-05-05" and android.employment == "Salaried, full-time"
    assert android.locations == ("Remote - Canada", "Toronto, ON") and android.remote
    assert android.text.startswith("Compensation: 140000, 170000, CAD, YEAR") and android.text.index("Kotlin") < android.text.index("made-up things")
    assert csm.company == "acmeco" and csm.location == "London, United Kingdom" and csm.text == "" and not csm.remote
    assert ai.closed == "Rippling job API: 404" and ai.url == f"https://ats.rippling.com/acmeco/jobs/{RIP_AI}"
    assert f"{RIPPLING}/11111111-2222-4333-8444-555555555552" not in [c[1] for c in f.opener.calls]


@pytest.mark.parametrize("status", [429, 503])
def test_rippling_partial_detail_retains_list_and_respects_refusal(status):
    jobs = fixture("rippling-jobs.json")
    f = fetcher({RIPPLING: jobs, f"{RIPPLING}/{RIP_ANDROID}": fixture("rippling-detail.json"),
                 f"{RIPPLING}/{jobs[1]['uuid']}": status, f"{RIPPLING}/{RIP_AI}": fixture("rippling-detail.json")})
    [board] = read_target(f, Target("Acme", rippling="acmeco"))
    assert not board.complete and board.partial and not board.error
    android, middle, last = board.found
    assert "Kotlin" in android.text and str(status) in middle.text_missing
    assert (f"{RIPPLING}/{RIP_AI}" in [c[1] for c in f.opener.calls]) == (status == 503)
    if status == 429:
        assert last.text_missing and "429" in board.partial
    else:
        assert "Kotlin" in last.text


def test_rippling_empty_detail_is_partial():
    f = fetcher({RIPPLING: fixture("rippling-jobs.json")[:1], f"{RIPPLING}/{RIP_ANDROID}": {}})
    [board] = read_target(f, Target("Acme", rippling="acmeco"))
    assert board.found[0].text_missing and board.partial and not board.complete


def test_rippling_answer_wrapped_in_items():
    found = rippling(fetcher({RIPPLING: {"items": fixture("rippling-jobs.json")}}), "acmeco", "Acme Co", want=lambda t: False)
    assert len(found) == 3 and {x.company for x in found} == {"Acme Co"}


# --- one company, robots.txt, the run, the discovery file ----------------------------------------

def test_read_target_reads_the_new_boards_and_respects_robots():
    pages = {WORKABLE: fixture("workable-widget.json"), RECRUITEE: fixture("recruitee-offers.json"),
             f"{BAMBOO}/list": fixture("bamboohr-list.json"), RIPPLING: fixture("rippling-jobs.json"),
             "https://acmeco.recruitee.com/robots.txt": "User-agent: *\nDisallow: /api/\n"}
    target = Target("Acme Co", workable="acmeco", recruitee="acmeco", bamboohr="acmeco", rippling="acmeco")
    f = fetcher(pages)
    results = {r.source: r for r in read_target(f, target, want=lambda t: False)}
    assert {s: len(r.found) for s, r in results.items()} == {"workable": 2, "recruitee": 0, "bamboohr": 3, "rippling": 3}
    assert results["recruitee"].refused and "robots.txt disallows" in results["recruitee"].error
    assert RECRUITEE not in [c[1] for c in f.opener.calls]
    assert all(r.complete for r in results.values())


def test_run_closes_leads_gone_from_a_full_new_board(conn):
    pages = {WORKABLE: fixture("workable-widget.json")}
    config = discover.Config([Target("Acme Co", workable="acmeco")])
    conn.execute("INSERT INTO leads (key, source, board, company, title, url, stage, first_seen, last_seen) VALUES "
                 "('workable:acmeco:OLD0000000', 'workable', 'acmeco', 'Acme Co', 'Android Lead', 'https://x', 'kept', "
                 "'2030-05-01', '2030-05-01')")
    conn.commit()
    result = discover.run(conn, config, fetcher(pages), today=TODAY)
    assert "workable:acmeco:A1B2C3D4E5" in [lead.found.key for lead in result.kept]
    assert conn.execute("SELECT stage FROM leads WHERE key = 'workable:acmeco:OLD0000000'").fetchone()[0] == "closed"


def test_load_config_new_board_keys(tmp_path):
    path = tmp_path / "discover.toml"
    path.write_text('[[company]]\nname = "Acme Co"\nworkable = "acmeco"\nrecruitee = "acmeco"\nbamboohr = "acme-co"\n'
                    'rippling = "acmeco-careers"\n', encoding="utf-8")
    [t] = discover.load_config(path).targets
    assert (t.workable, t.recruitee, t.bamboohr, t.rippling) == ("acmeco", "acmeco", "acme-co", "acmeco-careers")


@pytest.mark.parametrize("entry,message", [
    ('workable = "https://apply.workable.com/acmeco"', "must be a board name"),
    ('recruitee = "acmeco.recruitee.com"', "must be a board name"),
    ('bamboohr = "acme_co"', "must be a board name"),
    ('rippling = "ats.rippling.com/acmeco/jobs"', "must be a board name"),
])
def test_load_config_rejects_bad_new_boards(tmp_path, entry, message):
    path = tmp_path / "discover.toml"
    path.write_text(f'[[company]]\nname = "Acme Co"\n{entry}\n', encoding="utf-8")
    with pytest.raises(discover.DiscoverError, match=message):
        discover.load_config(path)


def test_sample_discovery_file_has_the_new_boards():
    config = discover.load_config(Path(__file__).resolve().parent.parent / "examples" / "discover-sample.toml")
    assert all(any(getattr(t, kind) for t in config.targets) for kind in ("workable", "recruitee", "bamboohr", "rippling"))
