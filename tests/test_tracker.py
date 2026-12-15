import sqlite3

import pytest

from job_agent import tracker

HEADER = '"ID","Company","Title","URL","Location","Variant","Fit","Found on","Closes","Stage","Proposal approved on","PDF approved on","Applied on","Result","Next action","Notes"'
ROW1 = '"2026-01-02-acme-android","Acme","Android Engineer","https://example.com/jobs/1","Remote (Canada); head office, Toronto","android","high","2026-01-01","","applied","2026-01-02","2026-01-02","2026-01-02","","wait; read jobs\\2026-01-02-acme-android\\notes.md","list ID A01; ""quoted"" word"'
ROW2 = '"2026-01-03-beta-swe","Beta Inc","Software Engineer","","Ottawa","software","medium","","2026-02-01","analysis","","","","","","" '.rstrip()


def write(path, rows):
    path.write_bytes(("\r\n".join([HEADER, *rows]) + "\r\n").encode("utf-8"))


def test_round_trip_is_byte_identical(conn, tmp_path):
    src = tmp_path / "tracker.csv"
    write(src, [ROW1, ROW2])
    assert tracker.import_csv(conn, src) == 2
    out = tmp_path / "out.csv"
    assert tracker.export_csv(conn, out) == 2
    assert out.read_bytes() == src.read_bytes()


def test_reimport_updates_and_keeps_order(conn, tmp_path):
    src = tmp_path / "tracker.csv"
    write(src, [ROW1, ROW2])
    tracker.import_csv(conn, src)
    write(src, [ROW1.replace('"applied"', '"interview"'), ROW2])
    tracker.import_csv(conn, src)
    rows = tracker.export_rows(conn)
    assert [r[0] for r in rows] == ["2026-01-02-acme-android", "2026-01-03-beta-swe"]
    assert rows[0][9] == "interview"
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events ORDER BY id")]
    assert kinds == ["imported", "imported", "reimported", "reimported"]


def test_unknown_stage_is_rejected(conn, tmp_path):
    src = tmp_path / "tracker.csv"
    write(src, [ROW2.replace('"analysis"', '"maybe"')])
    with pytest.raises(tracker.TrackerError):
        tracker.import_csv(conn, src)


def test_wrong_header_is_rejected(conn, tmp_path):
    src = tmp_path / "tracker.csv"
    src.write_text('"ID","Company"\r\n"x","y"\r\n', encoding="utf-8")
    with pytest.raises(tracker.TrackerError):
        tracker.import_csv(conn, src)


def test_stage_check_in_database(conn):
    conn.execute("INSERT INTO postings (id, company, title) VALUES ('p', 'C', 'T')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO applications (id, posting_id, stage) VALUES ('a', 'p', 'nope')")


def test_update_row_changes_only_the_named_columns(tmp_path):
    src = tmp_path / "tracker.csv"
    write(src, [ROW1, ROW2])
    assert tracker.update_row(src, "2026-01-03-beta-swe", {"Variant": "", "Next action": "posting text needed"}) == []
    rows = tracker.read_rows(src)
    assert rows[1]["Next action"] == "posting text needed" and rows[1]["Title"] == "Software Engineer"
    assert src.read_bytes().startswith(HEADER.replace(",", ",").encode("utf-8"))
    assert src.read_bytes().count(b"\r\n") == 3
    assert tracker.update_row(src, "nobody", {"Variant": "x"}) == ["No row for this job in tracker.csv."]
    assert "not found" in tracker.update_row(tmp_path / "none.csv", "x", {})[0]
