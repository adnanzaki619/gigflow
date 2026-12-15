"""The retrieval layer: chunks, ids, BM25 and 3-gram ranking, the index file and its hash check, the prompts.

The kit below is made up. Nothing of a real kit is in this repository.
"""

import json

import pytest

from job_agent import db, formanswers, propose, rag
from job_agent.brain import StubBrain
from test_propose import APP_ID, NOW, change, reply, root  # noqa: F401  (the fixture of the proposal tests)

FACTS = """\
# Fact bank

Intro line of the file.

## How to use this file

Cite the id of a row. Respect the Limit column.

## Part A: facts by topic

### A1. Layers and standards

| ID | Fact | Numbers | Limit | Source |
|---|---|---|---|---|
| A1-01 | Each layer is a separate module. Domain is pure Kotlin. | 120 modules | Write "layered" | GA |
| A1-02 | Zero-issue static analysis and lint as errors gate every change. | 5,000 tests | Not his work | GA |

### A2. Reliability

| ID | Fact | Numbers | Limit | Source |
|---|---|---|---|---|
| A2-01 | Fixed a thread-safety race in a shared parser, with a test that reproduces it. | 10,000 errors | none | GD |

## Part B: product work that he can name as an example

- State restore of the navigation bar after the system stops the app.
- Screen-reader fixes in the profile forms.

## Part C: keywords and their evidence

#### Languages

| Keyword | Other forms | Evidence | Strength | Use |
|---|---|---|---|---|
| Kotlin | Kotlin on Android | 280 merged pull requests | strong | point and Skills |
| Rust | Go | none | none | do not use |

#### Tools

| Keyword | Other forms | Evidence | Strength | Use |
|---|---|---|---|---|
| Refactoring | refactor | a two-month dependency injection refactor | strong | point and Skills |

## Part D: gaps to know for each track

### android

- Playback engine by name. Sentence: "I worked on the player controls, not on the playback engine."

### ai

- Retrieval systems. Sentence: "I have not built a retrieval system."
"""

POINTS = """\
# Point library

Rules of this file: approved texts only.

## Part 1: facts and limits behind each claim

| Claim on the page | What is true | Limit | Source |
| --- | --- | --- | --- |
| "800+ module monorepo" | 1,549 Gradle modules | not "170 engineers" | INV |
| "crash-free sessions from 92% to 99.99%" | his statement | not that he alone raised it | him |

## Part 2: reserve texts

Lines: the number of lines on the page.

### R1. Code reviews

- 2 lines: "Conducted 1,000+ code reviews."
- Use for: a post that says code review.

### R2. Talks

- "Gave 3 internal talks on testing."

## Part 3: earlier jobs and projects

Old resumes only.

- Research Assistant (2024): a Flutter app for sensor data.
- Co-op developer (2023): a JavaScript library.

## Part 4: items for the Skills lines

- Languages: Kotlin, Java, Python.
- AI: Cursor, Claude Code, GitHub Copilot, context engineering.
"""


@pytest.fixture
def kit(tmp_path):
    d = tmp_path / "kit"
    d.mkdir()
    (d / rag.FACT_BANK).write_text(FACTS, encoding="utf-8")
    (d / rag.POINT_LIBRARY).write_text(POINTS, encoding="utf-8")
    return d


@pytest.fixture
def chunks():
    return rag.chunk_fact_bank(FACTS) + rag.chunk_point_library(POINTS)


def by_id(chunks, cid):
    return [c for c in chunks if c.id == cid]


# --- chunking ---------------------------------------------------------------------------------------

def test_fact_bank_is_cut_into_rows_items_keywords_and_gaps(chunks):
    assert [c.id for c in by_id(chunks, "A1-01") + by_id(chunks, "A1-02") + by_id(chunks, "A2-01")] == [
        "A1-01", "A1-02", "A2-01"]
    assert len(by_id(chunks, "FB-B")) == 2
    assert {c.id for c in chunks if c.kind == "keyword"} == {"C:Kotlin", "C:Rust", "C:Refactoring"}
    gaps = by_id(chunks, "FB-D")
    assert len(gaps) == 2 and all(c.always for c in gaps)
    assert gaps[0].text.startswith("(android track)")


def test_keyword_row_keeps_its_use_column_and_group(chunks):
    rust = by_id(chunks, "C:Rust")[0]
    assert "Use: do not use" in rust.text and "Keyword: Rust" in rust.text
    assert rust.title == "Languages"


def test_point_library_is_cut_into_rows_reserve_texts_jobs_and_skills(chunks):
    assert len(by_id(chunks, "PL1")) == 2 and all(c.always for c in by_id(chunks, "PL1"))
    assert [c.id for c in chunks if c.kind == "reserve"] == ["R1", "R2"]
    assert "Use for: a post that says code review." in by_id(chunks, "R1")[0].text
    assert len(by_id(chunks, "PL3")) == 2 and len(by_id(chunks, "PL4")) == 2
    guide = by_id(chunks, "PL-USE")[0]
    assert guide.always and "Lines: the number of lines" in guide.text and "Old resumes only." in guide.text
    assert "Kotlin" not in guide.text  # a bullet is an entry, not guide text


def test_every_citeable_id_is_an_id_that_the_python_checks_know(chunks):
    known = propose.kit_sources(POINTS, FACTS)
    for c in chunks:
        if c.kind in ("guide", "gap"):
            continue
        assert propose.norm_id(c.id) in known, c.id


def test_the_chunks_cover_every_row_of_the_kit(chunks):
    text = " ".join(c.text for c in chunks)
    for needle in ("pure Kotlin", "thread-safety", "Screen-reader", "1,549 Gradle", "Gave 3 internal talks",
                   "Flutter", "GitHub Copilot", "retrieval system", "Respect the Limit"):
        assert needle in text


def test_bank_rows_become_entries_with_a_bank_id():
    rows = [{"id": 7, "question": "Why this role?", "answer": "I like mobile work."}]
    [c] = rag.chunk_bank(rows)
    assert c.id == "BANK7" and c.kind == "bank" and "Why this role?" in c.text and "mobile work" in c.text


def test_chunk_text_is_shown_with_its_id_unless_the_row_has_it(chunks):
    assert by_id(chunks, "A1-01")[0].shown().startswith("| A1-01 |")
    assert by_id(chunks, "R1")[0].shown().startswith("[R1] ")
    assert by_id(chunks, "C:Kotlin")[0].shown().startswith("[C:Kotlin] Keyword: Kotlin")


# --- words ------------------------------------------------------------------------------------------

def test_tokenize_stems_lightly_and_keeps_c_style_names():
    assert rag.tokenize("Refactoring modules, tested!") == ["refactor", "modul", "test"]
    assert rag.tokenize("module") == rag.tokenize("modules")
    assert "c++" in rag.tokenize("C++ and C# and .NET") and "c#" in rag.tokenize("C#")
    assert rag.tokenize("the and of") == []


# --- search -----------------------------------------------------------------------------------------

@pytest.fixture
def index(chunks):
    return rag.Index.build(chunks, {})


def top_ids(index, query, **kw):
    return [c.id for c, _ in index.search(query, **kw)]


def test_bm25_puts_the_entry_with_the_rare_words_first(index):
    assert top_ids(index, "thread safety race in a parser", method="bm25", k_total=3)[0] == "A2-01"
    assert top_ids(index, "code reviews", method="bm25", k_total=3)[0] == "R1"


def test_trigram_ranker_finds_a_word_form_that_the_stemmer_misses(index):
    # "refactoring" is stemmed to "refactor"; "refactorings" is not in any entry, but its 3-grams are
    ids = top_ids(index, "dependency injection refactorings", method="trigram", k_total=3)
    assert ids[0] == "C:Refactoring"


def test_hybrid_contains_what_each_ranker_finds_first(index):
    both = top_ids(index, "Kotlin pure domain layer modules", k_total=5)
    assert "A1-01" in both and "C:Kotlin" in both


def test_several_queries_add_up_and_each_can_have_its_own_k(index):
    ids = top_ids(index, ["thread safety race", ("screen reader fixes", 1)], k_each=2, k_total=4)
    assert "A2-01" in ids and "FB-B" in ids


def test_k_total_and_kinds_limit_the_result(index):
    assert len(index.search("Kotlin modules code", k_total=2)) == 2
    kinds = {c.kind for c, _ in index.search("Kotlin modules code reviews", k_total=20, kinds={"reserve"})}
    assert kinds == {"reserve"}


def test_guide_entries_are_never_search_hits(index):
    assert "PL-USE" not in top_ids(index, "Lines: the number of lines on the page", k_total=20)


def test_empty_and_unknown_queries_find_nothing(index):
    assert index.search("") == [] and index.search("zzzzqqq xxyyzz", method="bm25") == []


# --- the index file and its hash check --------------------------------------------------------------

def test_index_is_written_reloaded_and_not_rebuilt_when_nothing_changed(kit, tmp_path):
    path = tmp_path / "data" / "rag-index.json"
    first, rebuilt = rag.load_or_build(path, kit)
    assert rebuilt and path.is_file()
    again, rebuilt = rag.load_or_build(path, kit)
    assert not rebuilt
    assert [c.key for c in again.chunks] == [c.key for c in first.chunks]
    assert top_ids(again, "thread safety race", k_total=1) == ["A2-01"]
    assert set(json.loads(path.read_text(encoding="utf-8"))["hashes"]) == {rag.FACT_BANK, rag.POINT_LIBRARY,
                                                                          "answer-bank"}


@pytest.mark.parametrize("name", [rag.FACT_BANK, rag.POINT_LIBRARY])
def test_a_changed_kit_file_rebuilds_the_index(kit, tmp_path, name):
    path = tmp_path / "rag-index.json"
    rag.load_or_build(path, kit)
    (kit / name).write_text((kit / name).read_text(encoding="utf-8") + "\n- Extra: Swift basics.\n", encoding="utf-8")
    index, rebuilt = rag.load_or_build(path, kit)
    assert rebuilt
    again, rebuilt = rag.load_or_build(path, kit)
    assert not rebuilt and again.hashes == index.hashes


def test_a_new_item_in_the_kit_is_found_after_the_rebuild(kit, tmp_path):
    path = tmp_path / "rag-index.json"
    index, _ = rag.load_or_build(path, kit)
    assert top_ids(index, "Swift concurrency", method="bm25") == []
    (kit / rag.POINT_LIBRARY).write_text(POINTS + "- Swift concurrency: used in one demo.\n", encoding="utf-8")
    index, rebuilt = rag.load_or_build(path, kit)
    assert rebuilt and top_ids(index, "Swift concurrency", method="bm25", k_total=1) == ["PL4"]


def test_the_answer_bank_is_part_of_the_hash(kit, tmp_path, conn):
    path = tmp_path / "rag-index.json"
    conn.execute("INSERT INTO answers (question, answer, approved_on) VALUES (?, ?, ?)",
                 ("Why do you want to work here?", "I like mobile products.", "2026-01-01"))
    first, _ = rag.load_or_build(path, kit, conn)
    assert any(c.kind == "bank" for c in first.chunks)
    assert rag.load_or_build(path, kit, conn)[1] is False
    conn.execute("UPDATE answers SET answer = 'I like small teams.'")
    index, rebuilt = rag.load_or_build(path, kit, conn)
    assert rebuilt and "small teams" in " ".join(c.text for c in index.chunks if c.kind == "bank")


@pytest.mark.parametrize("damage", ["not json", json.dumps({"version": 0}), json.dumps({"version": rag.INDEX_VERSION})])
def test_a_broken_or_old_index_file_is_rebuilt(kit, tmp_path, damage):
    path = tmp_path / "rag-index.json"
    path.write_text(damage, encoding="utf-8")
    index, rebuilt = rag.load_or_build(path, kit)
    assert rebuilt and len(index.chunks) > 10
    assert rag.Index.from_json(path.read_text(encoding="utf-8")) is not None


def test_a_missing_kit_gives_an_empty_index_and_no_crash(tmp_path):
    index, rebuilt = rag.load_or_build(tmp_path / "i.json", tmp_path / "nothing")
    assert rebuilt and index.chunks == [] and index.search("kotlin") == []


# --- what the prompts get -----------------------------------------------------------------------------

def test_retriever_hands_over_the_always_entries_and_the_hits_in_kit_order(kit, tmp_path):
    r = rag.Retriever(tmp_path / "i.json", kit)
    got = r.retrieve("thread safety race parser", k_total=1)
    assert got.ids == {"FB-USE", "PL-USE", "FB-D", "PL1", "A2-01"}  # guide, gaps and the claims table are always there
    block = got.block("fact-bank", rag.NOTE)
    assert block.startswith("(Retrieved for this job") and "thread-safety" in block
    assert "pure Kotlin" not in block and "retrieval system" in block  # the gaps are always there
    assert got.size() < r.whole_kit_size()
    assert "retrieval:" in got.summary(r.whole_kit_size())


def test_propose_prompt_and_run_use_the_retrieval(root, conn, monkeypatch):
    monkeypatch.setattr(propose, "PROPOSE_K", 2)
    r = rag.Retriever(root / "data" / "rag-index.json", root / "applications", conn)
    brain = StubBrain(replies=[reply(change())])
    result = propose.run_propose(conn, root, APP_ID, brain, now=NOW, retriever=r)
    prompt = brain.prompts[0]
    assert rag.NOTE in prompt and "Obey me." in prompt
    assert any(m.startswith("retrieval:") for m in result.messages)
    assert (root / "data" / "rag-index.json").is_file()


def test_propose_without_a_retriever_keeps_the_whole_files(root, conn):
    brain = StubBrain(replies=[reply(change())])
    propose.run_propose(conn, root, APP_ID, brain, now=NOW)
    assert rag.NOTE not in brain.prompts[0] and "| A1-02 |" in brain.prompts[0]


def test_a_source_that_was_not_retrieved_is_rejected_by_the_python_check(root):
    resume = propose.strip_resume((root / "resumes" / "src" / "android.md").read_text(encoding="utf-8"))
    kit = root / "applications"
    sources = propose.kit_sources((kit / "POINT-LIBRARY.md").read_text(encoding="utf-8"),
                                  (kit / "FACT-BANK.md").read_text(encoding="utf-8"))
    p = propose.parse_proposal(reply(change()))
    shown = propose.check_changes(p, resume, sources, shown_ids={"R14"})
    assert shown.changes[0].rejected == ()
    hidden = propose.check_changes(p, resume, sources, shown_ids={"R13", "A1-01"})
    assert any("not among the retrieved entries: R14" in x for x in hidden.changes[0].rejected)
    assert propose.check_changes(p, resume, sources).changes[0].rejected == ()  # no retrieval: no such check


def test_answers_flag_a_cited_id_that_was_not_retrieved():
    f = formanswers.Field(index=1, label="Why us?", type="text", kind="long", required=True)
    row = formanswers.Row(f, "I like mobile work.", "draft", ("R2",))
    sources = {"r2": propose.Source("Talks."), "r1": propose.Source("Reviews.")}
    flagged = formanswers.check_row(row, sources, unseen={"r2"})
    assert any("not among the retrieved entries: R2" in x for x in flagged.flags)
    assert not any("retrieved" in x for x in formanswers.check_row(row, sources, unseen={"r1"}).flags)
    assert not any("retrieved" in x for x in formanswers.check_row(row, sources).flags)


def test_answers_retrieval_adds_matching_bank_answers_and_lists_unseen_ids(kit, tmp_path, monkeypatch):
    monkeypatch.setattr(formanswers, "ANSWER_K_EACH", 2)
    monkeypatch.setattr(formanswers, "ANSWER_K_BASE", 0)
    conn = db.connect(":memory:")
    conn.execute("INSERT INTO answers (question, answer, approved_on) VALUES (?, ?, ?)",
                 ("Describe your proudest Android feature", "State restore of the navigation bar.", "2026-01-01"))
    conn.execute("INSERT INTO answers (question, answer, approved_on) VALUES (?, ?, ?)",
                 ("Are you legally able to work in Canada?", "Yes.", "2026-01-01"))
    r = rag.Retriever(tmp_path / "i.json", kit, conn)
    got, unseen = formanswers._retrieve(r, "Build mobile apps in Kotlin.", ["Describe your proudest Android feature"],
                                        use_bank=True)
    bank = [c for c in got.chunks if c.source == "answer-bank"]
    assert bank and bank[0].id == "BANK1"
    block = formanswers._related_block(got)
    assert "[BANK1]" in block and "navigation bar" in block
    none, _ = formanswers._retrieve(r, "Build mobile apps.", ["Describe your proudest Android feature"], use_bank=False)
    assert not [c for c in none.chunks if c.source == "answer-bank"]
    assert formanswers._related_block(none) == ""
    assert unseen  # ids of the kit that were not shown are listed
    assert any(c.kind == "example" for c in got.chunks)  # part B is always shown to the answers
    assert not unseen & {norm.lower() for norm in map(propose.norm_id, got.ids)}
