"""The MCP server: read-only tools, no contact data, in-memory and stdio round trips.

All data is made up: the kit comes from the public eval sample, the profile from examples/sample-profile.yaml.
"""

import asyncio
import json
import os
import shutil
import sys

import pytest

from gigflow import cli, db, mcpserver, rag
from gigflow.config import REPO_ROOT, load_settings
from gigflow.mcpserver import McpError, Redactor, Store

SAMPLE = REPO_ROOT / "examples" / "eval-sample"
JOB = "2026-01-15-brightwave-android-developer"
OTHER = "2026-01-16-quillbase-ai-developer-tools"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A made-up workspace (kit, one Review 1 package) and a private data folder (profile, database)."""
    root, data = tmp_path / "workspace", tmp_path / "data"
    shutil.copytree(SAMPLE / "workspace", root)
    data.mkdir()
    shutil.copyfile(REPO_ROOT / "examples" / "sample-profile.yaml", data / "profile.yaml")
    package = json.loads((SAMPLE / "packages" / "review1-android.json").read_text(encoding="utf-8"))
    package.update(job=JOB, company="Brightwave Media", title="Android Developer", stage="proposal sent",
                   fit="high", fit_reason="Meets each item.", eligible=True, eligibility_reason="Hybrid in Canada.",
                   variant_reason="Android work.", gaps=["GraphQL."], question="", needs_person=[],
                   build={"ready": True, "pages": 1, "free_pt": 12, "checks_pass": 27, "checks_fail": 0,
                          "pdf": "C:/private/preview.pdf"}, preview_pdf="C:/private/preview.pdf")
    package["keywords"] = [{"item": "GraphQL", "priority": "preferred", "class": "D",
                            "status": "Needs confirmation", "where": "withheld"}]
    package["answers"][0]["answer"] += " Write to alex@example.com or +1 555 010 0199."
    package["answers"][2]["answer"] = "alex@example.com"
    folder = root / "applications" / "jobs" / JOB
    folder.mkdir(parents=True)
    (folder / "review1.json").write_text(json.dumps(package), encoding="utf-8")
    conn = db.connect(data / "gigflow.sqlite3")
    with conn:
        for app_id, company, title, stage in ((JOB, "Brightwave Media", "Android Developer", "proposal sent"),
                                              (OTHER, "Quillbase", "AI Developer Tools", "applied")):
            conn.execute("INSERT INTO postings (id, company, title, url, location) VALUES (?, ?, ?, ?, ?)",
                         (app_id, company, title, "https://example.com/" + app_id, "Canada"))
            conn.execute("INSERT INTO applications (id, posting_id, variant, fit, stage, notes) VALUES (?, ?, 'android', 'high', ?, ?)",
                         (app_id, app_id, stage, "mail alex@example.com about the interview"))
            db.add_event(conn, app_id, "intake", "folder made")
        conn.execute("INSERT INTO answers (question, answer, source_application_id, approved_on) VALUES "
                     "('Describe your proudest Android feature', 'Screen-reader support in 6 screens.', ?, '2026-01-15')", (JOB,))
        conn.execute("INSERT INTO answers (question, answer, source_application_id, approved_on) VALUES "
                     "('Why do you want to work here?', 'I like video apps.', ?, '2026-01-16')", (OTHER,))
    conn.close()
    env = {"GIGFLOW_DATA": str(data), "GIGFLOW_SEARCH_ROOT": str(root)}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return {"root": root, "data": data, "env": env, "folder": folder}


@pytest.fixture
def store(world):
    return Store(load_settings())


def walk(value):
    """Every string in a nested result."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v)


# --- the tools --------------------------------------------------------------------------------

def test_search_kit_returns_entries_with_source_ids(store):
    result = store.search_kit("code review pull requests", k=5)
    ids = [e["id"] for e in result["entries"]]
    assert result["count"] == len(ids) <= 5
    assert "R1" in ids
    entry = next(e for e in result["entries"] if e["id"] == "R1")
    assert entry["kind"] == "reserve" and entry["source"] == "point-library" and "400+ pull requests" in entry["text"]
    assert all(e["source"] in ("fact-bank", "point-library") for e in result["entries"])  # not the answer bank


def test_search_kit_ids_are_the_ids_the_checks_know(store):
    from gigflow import propose

    known = propose.kit_sources((store.kit_dir / "POINT-LIBRARY.md").read_text(encoding="utf-8"),
                                (store.kit_dir / "FACT-BANK.md").read_text(encoding="utf-8"))
    for e in store.search_kit("kotlin compose crash accessibility", k=25)["entries"]:
        assert (propose.norm_id(e["id"]) in known) == e["citeable"]
        assert e["citeable"] == (e["kind"] != "gap")


def test_search_kit_clamps_k_and_needs_words(store):
    assert store.search_kit("Kotlin", k=1000)["count"] <= mcpserver.MAX_K
    assert store.search_kit("Kotlin", k=0)["count"] == 1
    with pytest.raises(McpError, match="Give words"):
        store.search_kit("   ")
    with pytest.raises(McpError, match="k must be a number"):
        store.search_kit("Kotlin", k="many")


def test_search_answers_finds_the_bank_entry(store):
    result = store.search_answers("proudest Android feature")
    first = result["entries"][0]
    assert first["id"] == "BANK1" and first["answer"] == "Screen-reader support in 6 screens."
    assert first["from_job"] == JOB and first["approved_on"] == "2026-01-15"
    assert all(e["id"].startswith("BANK") for e in result["entries"])


def test_list_jobs_and_get_job(store):
    jobs = store.list_jobs()["jobs"]
    assert [j["id"] for j in jobs] == [OTHER, JOB]  # newest first
    by_id = {j["id"]: j for j in jobs}
    assert by_id[JOB]["has_review1"] is True and by_id[OTHER]["has_review1"] is False
    assert by_id[JOB]["company"] == "Brightwave Media" and by_id[JOB]["stage"] == "proposal sent"
    assert [j["id"] for j in store.list_jobs(stage="applied")["jobs"]] == [OTHER]
    assert store.list_jobs(limit=1)["count"] == 1
    job = store.get_job(JOB)
    assert job["title"] == "Android Developer" and job["recent_events"][0]["kind"] == "intake"
    assert "posting_id" not in job


def test_get_review_keeps_the_changes_and_their_sources(store):
    review = store.get_review(JOB)
    assert review["keywords"] == [{"item": "GraphQL", "priority": "preferred", "class": "D",
                                    "status": "Needs confirmation"}]
    assert review["fit"] == "high" and review["variant"] == "android" and review["gaps"] == ["GraphQL."]
    assert [c["n"] for c in review["changes"]] == [1, 2]
    assert review["changes"][0]["sources"] == ["R1", "PL1"] and "400+" in review["changes"][0]["new"]
    assert review["build"]["ready"] is True and "pdf" not in review["build"]  # no local paths
    assert "preview_pdf" not in review


def test_bad_ids_and_missing_things_are_errors(store):
    for bad in ("../secrets", "..\\x", "a/b", "", "x" * 200, "UPPER-CASE-ID"):
        with pytest.raises(McpError, match="Not a job id"):
            store.get_review(bad)
    with pytest.raises(McpError, match="No job with this id"):
        store.get_job("2026-01-20-nothing-here")
    with pytest.raises(McpError, match="No Review 1 package"):
        store.get_review(OTHER)


def test_a_broken_package_is_an_error(store, world):
    (world["folder"] / "review1.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(McpError, match="not a package"):
        store.get_review(JOB)


# --- contact data -----------------------------------------------------------------------------

def test_no_contact_data_in_any_output_by_default(store):
    outputs = [store.get_review(JOB), store.get_job(JOB), store.list_jobs(), store.search_kit("email phone"),
               store.search_answers("feature")]
    text = "\n".join(s for o in outputs for s in walk(o))
    for secret in ("alex@example.com", "555 010 0199", "linkedin.com/in/example", "github.com/example"):
        assert secret not in text
    assert mcpserver.REMOVED in text  # the notes and the drafted answer had them


def test_standing_answers_are_withheld_by_default(store):
    answers = {a["n"]: a for a in store.get_review(JOB)["answers"]}
    assert answers[3]["source"] == "standing" and answers[3]["answer"] == mcpserver.WITHHELD
    assert "screen-reader" in answers[1]["answer"] and answers[2]["source"] == "bank"


def test_include_personal_turns_it_off_for_the_whole_server(world):
    store = Store(load_settings(), include_personal=True)
    answers = {a["n"]: a for a in store.get_review(JOB)["answers"]}
    assert answers[3]["answer"] == "alex@example.com"
    assert "+1 555 010 0199" in answers[1]["answer"]


def test_profile_contact_values_are_removed_even_in_odd_forms(world):
    store = Store(load_settings())
    r = store.redactor
    assert "555" not in r.text("call (555) 010-0199 or +1 555 010 0199")
    assert "example" not in r.text("see https://www.linkedin.com/in/example and github.com/example/repo")
    assert r.text("92% to 99.99%, 1,549 modules, 2026-12-14 12:35, A1-05") == "92% to 99.99%, 1,549 modules, 2026-12-14 12:35, A1-05"
    assert r.clean({"a": ["x@y.org", 3, None]}) == {"a": [mcpserver.REMOVED, 3, None]}
    assert Redactor(include_personal=True).text("x@y.org") == "x@y.org"


# --- read-only --------------------------------------------------------------------------------

def test_nothing_is_written(store, world):
    watched = [world["data"] / "gigflow.sqlite3", world["folder"] / "review1.json",
               *(world["root"] / "applications").glob("*.md")]
    before = {p: p.read_bytes() for p in watched}
    for call in (lambda: store.search_kit("kotlin"), lambda: store.search_answers("feature"),
                 lambda: store.list_jobs(), lambda: store.get_job(JOB), lambda: store.get_review(JOB)):
        call()
    assert {p: p.read_bytes() for p in watched} == before
    assert not (world["data"] / rag.INDEX_NAME).exists()  # the index is built in memory
    assert sorted(p.name for p in world["data"].iterdir()) == ["gigflow.sqlite3", "profile.yaml"]
    with pytest.raises(Exception, match="readonly"):
        store._conn().execute("DELETE FROM answers")


def test_the_index_file_of_the_rag_command_is_used_when_it_is_fresh(store, world):
    retriever = rag.Retriever(world["data"] / rag.INDEX_NAME, world["root"] / "applications", db.connect(world["data"] / "gigflow.sqlite3"))
    retriever.index()
    assert (world["data"] / rag.INDEX_NAME).is_file()
    assert store.index().hashes == retriever.index().hashes
    # a changed kit file: the stored index is stale and the server rebuilds in memory
    kit = world["root"] / "applications" / "FACT-BANK.md"
    kit.write_text(kit.read_text(encoding="utf-8") + "\n- A new example about gradle caches.\n", encoding="utf-8")
    store._index = None
    assert any("gradle caches" in e["text"] for e in store.search_kit("gradle caches")["entries"])


def test_the_server_needs_the_private_folders(tmp_path, monkeypatch):
    monkeypatch.delenv("GIGFLOW_DATA", raising=False)
    monkeypatch.delenv("GIGFLOW_SEARCH_ROOT", raising=False)
    monkeypatch.setenv("GIGFLOW_CONFIG", str(tmp_path / "none.toml"))
    with pytest.raises(mcpserver.ConfigError):
        Store(load_settings())


# --- through the protocol ---------------------------------------------------------------------

def call(server, name, args=None):
    from mcp.client import Client

    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, args or {})

    return asyncio.run(go())


def test_server_lists_exactly_the_read_only_tools(store):
    from mcp.client import Client

    server = mcpserver.build_server(store)

    async def go():
        async with Client(server) as client:
            return await client.list_tools()

    tools = asyncio.run(go()).tools
    assert sorted(t.name for t in tools) == sorted(mcpserver.TOOLS)
    for t in tools:
        assert t.annotations.read_only_hint is True and t.annotations.destructive_hint is False
        assert t.description
    schema = next(t for t in tools if t.name == "search_kit").input_schema
    assert schema["required"] == ["query"] and "k" in schema["properties"]
    assert not any(w in t.name for t in tools for w in ("create", "update", "write", "delete", "approve", "send", "apply"))


def test_in_memory_round_trip(store):
    server = mcpserver.build_server(store)
    result = call(server, "search_kit", {"query": "code review", "k": 3})
    assert not result.is_error
    data = result.structured_content
    assert data["count"] <= 3 and data["entries"][0]["id"]
    review = call(server, "get_review", {"job_id": JOB}).structured_content
    assert review["job"] == JOB and review["changes"][0]["sources"] == ["R1", "PL1"]


def test_in_memory_errors_are_tool_errors(store):
    server = mcpserver.build_server(store)
    result = call(server, "get_job", {"job_id": "2026-01-20-nothing-here"})
    assert result.is_error
    assert "No job with this id" in json.dumps([c.model_dump() for c in result.content])
    assert call(server, "get_review", {"job_id": "../x"}).is_error


def test_stdio_round_trip_in_a_subprocess(world):
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters

    params = StdioServerParameters(command=sys.executable, args=["-m", "gigflow.cli", "mcp"],
                                   env={**os.environ, **world["env"]}, cwd=str(REPO_ROOT))

    async def go():
        async with Client(params) as client:
            tools = await client.list_tools()
            found = await client.call_tool("search_kit", {"query": "screen reader accessibility", "k": 4})
            jobs = await client.call_tool("list_jobs", {"stage": "applied"})
            review = await client.call_tool("get_review", {"job_id": JOB})
            return tools, found, jobs, review

    tools, found, jobs, review = asyncio.run(asyncio.wait_for(go(), timeout=60))
    assert len(tools.tools) == 5
    assert "R2" in [e["id"] for e in found.structured_content["entries"]]
    assert [j["id"] for j in jobs.structured_content["jobs"]] == [OTHER]
    text = json.dumps(review.structured_content)
    assert "alex@example.com" not in text and mcpserver.WITHHELD in text


def test_mcp_command_without_config_fails_on_stderr_only(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GIGFLOW_DATA", raising=False)
    monkeypatch.delenv("GIGFLOW_SEARCH_ROOT", raising=False)
    monkeypatch.setenv("GIGFLOW_CONFIG", str(tmp_path / "none.toml"))
    with pytest.raises(SystemExit) as e:
        cli.main(["mcp"])
    out = capsys.readouterr()
    assert e.value.code == 1 and out.out == "" and "mcp: ERROR" in out.err  # stdout is the protocol: nothing else on it
