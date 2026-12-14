from job_agent import answers

SAMPLE = """Acme, Android Engineer: answers for the application form
Approved on 2026-01-02.

Form page:
https://example.com/apply

Name:
Alex Example

Email:
alex@example.com

Links to your apps:
(check that the links open)
https://example.com/app1 and https://example.com/app2

Do you have a minimum of 2 years of experience?
Yes

Describe your proudest feature.
First line of the answer.
Second line of the answer.

Are you based in New York?
No (lives in Springfield; the post lists Remote (Canada))

If the form shows a list of locations: Remote (Canada).
"""


def test_parse_skips_header_and_profile_fields():
    got = answers.parse_answers_text(SAMPLE)
    assert [a.question for a in got] == [
        "Links to your apps",
        "Do you have a minimum of 2 years of experience?",
        "Describe your proudest feature.",
        "Are you based in New York?",
    ]
    assert got[0].note == "check that the links open"
    assert got[2].answer == "First line of the answer.\nSecond line of the answer."
    assert got[3].answer == "No"
    assert got[3].note == "lives in Springfield; the post lists Remote (Canada)"


def test_seed_is_idempotent_and_links_source(conn, tmp_path):
    conn.execute("INSERT INTO postings (id, company, title) VALUES ('app1', 'Acme', 'Android')")
    conn.execute("INSERT INTO applications (id, posting_id, stage) VALUES ('app1', 'app1', 'applied')")
    f = tmp_path / "answers.txt"
    f.write_text(SAMPLE, encoding="utf-8")
    assert answers.seed_from_file(conn, f, "2026-01-02", "app1") == 4
    assert answers.seed_from_file(conn, f, "2026-01-02", "app1") == 0
    row = conn.execute("SELECT * FROM answers WHERE question LIKE 'Describe%'").fetchone()
    assert row["source_application_id"] == "app1" and row["approved_on"] == "2026-01-02"


def test_find_ranks_by_shared_words(conn):
    answers.add_answer(conn, answers.Answer("Describe your proudest Android feature", "A"), "2026-01-02")
    answers.add_answer(conn, answers.Answer("Are you based in New York?", "No"), "2026-01-02")
    hits = answers.find(conn, "What is the Android feature you are proudest of?")
    assert hits[0]["answer"] == "A"
