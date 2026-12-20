"""Queue, imported reminders and lead warnings using a temporary dashboard and fake discovery."""

from datetime import date

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from test_leads_applied import to_stage
from test_sources_more import LISTING, fetcher, ld_page
from test_web import OTHER, add_job, make_client, package, sql, wjson, world  # noqa: F401

from gigflow import db, discover
from gigflow.sources import Target


def test_ineligible_analysis_is_actionable_only_after_the_package_arrives(world):
    client, _ = make_client(world)
    assert "Sample Inc" in client.get("/?show=progress").text
    assert "Sample Inc" not in client.get("/?show=needs").text
    wjson(world.jobs / OTHER / "review1.json", {**package(), "job": OTHER, "eligible": False})
    needs = client.get("/?show=needs").text
    assert "Sample Inc" in needs and "Not eligible: skip it" in needs
    assert 'id="h-progress"' not in client.get("/").text
    html = client.get(f"/job/{OTHER}").text
    assert "Not eligible: skip it" in html and f'action="/job/{OTHER}/skip"' in html


def test_imported_follow_up_and_outcome_without_a_job_folder(world):
    app_id = "2026-01-01-imported"
    conn = db.connect(world.db_path)
    add_job(conn, app_id, "Imported", "Android Engineer", "applied")
    conn.close()
    to_stage(world, app_id, "applied", applied_on="2026-01-01", next_action="follow up on 2026-01-08")
    client, _ = make_client(world)
    url = f"/job/{app_id}"
    assert "Imported" in client.get("/?show=needs").text
    assert f'action="{url}/follow-up"' in client.get(url).text
    assert client.post(url + "/follow-up", data={"clear": "1"}).status_code == 303
    assert sql(world, "SELECT next_action FROM applications WHERE id = ?", app_id)[0][0] == ""
    assert client.post(url + "/outcome", data={"outcome": "interview", "on": date.today().isoformat()}).status_code == 303
    assert sql(world, "SELECT stage FROM applications WHERE id = ?", app_id)[0][0] == "interview"
    assert "Interview" in client.get(url).text
    assert client.post(url + "/skip").status_code == 404
    assert not (world.jobs / app_id).exists()


@pytest.mark.parametrize("app_id", ["invalid.name", "not-yet-applied"])
def test_tracking_exception_keeps_id_and_stage_checks(world, app_id):
    conn = db.connect(world.db_path)
    add_job(conn, app_id, "Test", "Android Developer", "applied" if "." in app_id else "analysis")
    conn.close()
    client, _ = make_client(world)
    url = f"/job/{app_id}"
    assert client.get(url).status_code == 404
    assert client.post(url + "/outcome", data={"outcome": "withdrawn"}).status_code == 404
    assert client.post(url + "/follow-up", data={"clear": "1"}).status_code == 404


def test_liveness_warning_survives_discovery_and_preparation_preview(world):
    job = "https://careers.acme.example/jobs/21"
    pages = {LISTING: ld_page(("21", "Android Engineer", job, "")), job: 503}
    conn = db.connect(world.db_path)
    result = discover.run(conn, discover.Config([Target("Acme Co", pages=(LISTING,))]), fetcher(pages))
    assert result.live_unchecked == 1
    lead_id = conn.execute("SELECT rowid FROM leads WHERE url = ?", (job,)).fetchone()[0]
    conn.close()
    client, _ = make_client(world)
    for url in ("/leads", f"/leads/{lead_id}/prepare"):
        assert "still open? not checked" in client.get(url).text
