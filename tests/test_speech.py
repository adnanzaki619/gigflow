"""The ElevenLabs client, its cache and the audio panel of the dashboard, against a fake of the API on this computer.

No test reaches the real service, and none needs a key: KEY is made up."""

import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from test_review import ps, root  # noqa: E402,F401  (fixtures of the review tests)
from test_web import TOKEN, make_client, world  # noqa: E402,F401

from gigflow import db, onboard, speech  # noqa: E402
from gigflow.speech import SpeechError  # noqa: E402

KEY = "sk_made_up_key_0123456789abcdef"
VOICE = "madeUpVoice123"
MP3 = b"\xff\xfb\x90\x00" + bytes(range(256)) * 8


@pytest.fixture
def api():
    """A fake of the speech API: records each request, answers as `api.answer` says."""
    state = SimpleNamespace(calls=[], status=200, body=MP3, headers={}, wait=None, cut=False)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state.calls.append({"path": self.path, "key": self.headers.get("xi-api-key"), "json": json.loads(body)})
            if state.wait:
                state.wait.wait(10)
            try:
                self.send_response(state.status)
                for name, value in state.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(state.body) + (50 if state.cut else 0)))
                self.end_headers()
                self.wfile.write(state.body)
            except OSError:
                pass  # the client gave up (the timeout test)

        def do_GET(self):
            state.calls.append({"path": self.path, "key": self.headers.get("xi-api-key"), "json": None})
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    if state.wait:
        state.wait.set()
    server.shutdown()
    server.server_close()


def settings(api, **kw):
    return speech.Settings(**{"key": KEY, "voice": VOICE, "api": api.url, **kw})


def error(status, code=None, **kw):
    detail = {"type": "x", "code": code, "message": f"raw text with {KEY}", "request_id": "r1"}
    return {"status": status, "body": json.dumps({"detail": detail}).encode(), **kw}


# --- settings -----------------------------------------------------------------------------------------

def test_settings_come_from_the_environment():
    assert not speech.load({}).ready and speech.load({}).problem == "ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID not set"
    assert speech.load({"ELEVENLABS_API_KEY": KEY}).problem == "ELEVENLABS_VOICE_ID not set"  # no default voice
    s = speech.load({"ELEVENLABS_API_KEY": f" {KEY} ", "ELEVENLABS_VOICE_ID": VOICE})
    assert s.ready and s.key == KEY and s.model == "eleven_flash_v2_5" and not s.companies and s.api == speech.API
    s = speech.load({"ELEVENLABS_MODEL_ID": "eleven_v4_turbo", "GIGFLOW_BRIEFING_NAMES": "1"})
    assert s.model == "eleven_v4_turbo" and s.companies
    assert not speech.load({"GIGFLOW_BRIEFING_NAMES": "0"}).companies


@pytest.mark.parametrize("kw, name", [({"key": "sk_a\r\nX: y"}, "ELEVENLABS_API_KEY"), ({"key": "sk_\u00e9"}, "ELEVENLABS_API_KEY"),
                                      ({"voice": "../v1/user"}, "ELEVENLABS_VOICE_ID"), ({"voice": "a?b=c"}, "ELEVENLABS_VOICE_ID"),
                                      ({"model": "a b"}, "ELEVENLABS_MODEL_ID")])
def test_a_setting_that_would_break_the_request_is_refused_without_showing_it(api, tmp_path, kw, name):
    s = settings(api, **kw)
    assert s.problem == f"{name} has a character that cannot be right"
    with pytest.raises(SpeechError, match=name):
        speech.create(s, "Hello.", tmp_path)
    assert not api.calls


def test_the_key_is_not_in_the_text_form_of_the_settings(api):
    assert KEY not in repr(settings(api)) and KEY not in str(settings(api))


# --- the request and the cache ----------------------------------------------------------------------------

def test_one_request_with_the_right_shape_then_the_saved_file(api, tmp_path):
    s = settings(api)
    path = speech.create(s, "Hello there.", tmp_path)
    assert api.calls == [{"path": f"/v1/text-to-speech/{VOICE}?output_format=mp3_44100_128", "key": KEY,
                          "json": {"text": "Hello there.", "model_id": "eleven_flash_v2_5"}}]
    assert path.read_bytes() == MP3 and path.parent == tmp_path / "briefing-audio"
    assert speech.create(s, "Hello there.", tmp_path) == path and len(api.calls) == 1  # no second bill
    assert [p.name for p in path.parent.iterdir()] == [path.name] and KEY not in path.name


def test_text_voice_and_model_each_make_their_own_file(api, tmp_path):
    names = {speech.audio_name(settings(api, **kw), text) for text, kw in (
        ("A", {}), ("B", {}), ("A", {"voice": "other"}), ("A", {"model": "eleven_v4_turbo"}))}
    assert len(names) == 4
    assert speech.audio_name(settings(api, key="another"), "A") in names


def test_old_files_are_pruned(api, tmp_path):
    folder = tmp_path / "briefing-audio"
    folder.mkdir()
    for i in range(30):
        f = folder / f"{i:064x}.mp3"
        f.write_bytes(MP3)
        os.utime(f, (1000 + i, 1000 + i))
    (folder / "left.tmp").write_bytes(b"x")
    os.utime(folder / "left.tmp", (1000, 1000))
    path = speech.create(settings(api), "New.", tmp_path)
    left = sorted(p.name for p in folder.iterdir())
    assert len(left) == speech.KEEP and path.name in left and f"{29:064x}.mp3" in left and f"{10:064x}.mp3" not in left


def test_only_cache_names_are_served(tmp_path):
    (tmp_path / "secret.mp3").write_bytes(MP3)
    for name in ("../secret", "secret", "", "A" * 64, "a" * 63):
        assert speech.find(tmp_path, name) is None


# --- errors ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("answer, says", [
    (error(401, "invalid_api_key"), "did not accept the API key"),
    (error(402, "insufficient_credits"), "used up"),
    (error(403, "insufficient_permissions"), "not allowed to make speech"),
    (error(403, "voice_access_denied"), "Voice Design"),
    (error(403, "subscription_required"), "paid ElevenLabs plan"),
    (error(429, "rate_limit_exceeded"), "Wait a minute"),
    (error(429, "concurrent_limit_exceeded"), "Wait a minute"),
    (error(401), "did not accept the API key"),
    (error(402, "something_new"), "more credits or a paid plan"),
    (error(403, KEY), "refused this request"),
    ({"status": 401, "body": b'{"detail": {"status": "quota_exceeded", "message": "m"}}'}, "used up"),  # the older shape
    ({"status": 404, "body": b""}, "does not know this voice"),
    ({"status": 422, "body": b'{"detail": [{"loc": ["body", "text"], "msg": "m", "type": "t"}]}'}, "could not use this request"),
    ({"status": 500, "body": b"<html>oops</html>"}, "problem on its side (error 500)"),
    ({"status": 418, "body": b'{"detail": "tea"}'}, "error 418"),
    ({"status": 418, "body": b'["odd"]'}, "error 418"),
    ({"status": 418, "body": b'{"detail": {"code": ["odd"]}}'}, "error 418"),
    ({"status": 418, "body": b"\xff\xfe\x00"}, "error 418"),
    ({"status": 200, "body": b'{"ok": true}'}, "not with a complete MP3"),
    ({"status": 200, "body": b""}, "not with a complete MP3"),
    ({"status": 200, "cut": True}, "not with a complete MP3"),
])
def test_each_error_is_plain_and_sent_once(api, tmp_path, answer, says):
    vars(api).update(answer)
    with pytest.raises(SpeechError) as e:
        speech.create(settings(api), "Hello.", tmp_path)
    assert says in str(e.value) and KEY not in str(e.value) and "raw text" not in str(e.value)
    assert e.value.__cause__ is None and len(api.calls) == 1 and not (tmp_path / "briefing-audio").exists()


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_not_followed(api, tmp_path, status):
    vars(api).update(status=status, headers={"Location": f"{api.url}/elsewhere"}, body=b"")
    with pytest.raises(SpeechError, match="not followed"):
        speech.create(settings(api), "Hello.", tmp_path)
    assert len(api.calls) == 1


def test_a_timeout_is_not_tried_again(api, tmp_path):
    api.wait = threading.Event()
    with pytest.raises(SpeechError, match="did not answer in time. It may have used credits already"):
        speech.create(settings(api, timeout=0.2), "Hello.", tmp_path)
    assert len(api.calls) == 1


def test_no_connection_says_nothing_was_sent(tmp_path):
    with pytest.raises(SpeechError, match="could not be reached. Nothing was sent"):
        speech.create(speech.Settings(KEY, VOICE), "Hello.", tmp_path)  # conftest refuses every https connection


# --- the dashboard ----------------------------------------------------------------------------------------------

def dashboard(world, api, **kw):
    c, dash = make_client(world, token=kw.pop("token", None))
    dash.speech = settings(api, **kw) if api else speech.Settings()
    return c, dash


def version_of(html):
    return re.search(r'name="version" value="([0-9a-f]{64})"', html).group(1)


def press(c, version=None, **kw):
    return c.post("/briefing/audio", data={"version": version or version_of(c.get("/").text)}, **kw)


def test_without_a_key_the_written_briefing_stays_and_nothing_can_be_sent(world):
    c, _ = dashboard(world, None)
    html = c.get("/").text
    assert "Daily briefing" in html and "One application package is waiting for your review: Example Co." in html
    assert "Audio is off: ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID not set." in html
    assert "Create audio" not in html and "<audio" not in html
    assert c.post("/briefing/audio", data={"version": "x"}).status_code == 303
    assert not (world.db_path.parent / "briefing-audio").exists()


def test_the_page_shows_the_exact_text_before_the_click_and_sends_nothing(world, api):
    c, _ = dashboard(world, api)
    for path in ("/", "/", "/?show=needs", "/leads"):
        assert c.get(path).status_code == 200
    html = c.get("/").text
    text = ("Here is your job search briefing. One job needs you. One application package is waiting for your review.")
    assert f'<p class="block before">{text}</p>' in html and f"{len(text)} characters, no names" in html
    assert "Create audio" in html and "<audio" not in html and not api.calls


def test_create_then_play_and_the_payload_has_no_name(world, api):
    c, _ = dashboard(world, api)
    shown = re.search(r'<p class="block before">(.*?)</p>', c.get("/").text).group(1)
    r = press(c)
    assert r.status_code == 303 and r.headers["location"] == "/#briefing"
    assert [x["json"]["text"] for x in api.calls] == [shown]
    sent = json.dumps(api.calls[0]["json"])
    for private in ("Example", "Sample", "Mobile", "Engineer", "http", "Jane", "Kotlin", "2026"):
        assert private not in sent
    html = c.get("/").text
    src = re.search(r'<audio controls preload="metadata" src="([^"]+)"', html).group(1)
    assert "autoplay" not in html and "Create audio" not in html
    r = c.get(src)
    assert r.content == MP3 and r.headers["content-type"] == "audio/mpeg" and "private" in r.headers["cache-control"]
    r = c.get(src, headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and r.content == MP3[:10]  # seeking and Safari need ranges
    assert "media-src" not in r.headers["content-security-policy"] and "default-src 'self'" in r.headers["content-security-policy"]
    assert len(api.calls) == 1


def test_company_names_are_sent_only_when_asked_for(world, api):
    c, _ = dashboard(world, api, companies=True)
    assert "with company names" in c.get("/").text
    press(c)
    sent = api.calls[0]["json"]["text"]
    assert "Example Co" in sent and "Mobile Engineer" not in sent


def test_a_changed_briefing_is_shown_before_it_is_sent(world, api):
    c, _ = dashboard(world, api)
    old = version_of(c.get("/").text)
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'interview'")
    conn.close()
    press(c, old)
    assert not api.calls and "The briefing changed since the page loaded." in c.get("/").text
    press(c)
    assert len(api.calls) == 1 and "interview stage" in api.calls[0]["json"]["text"]


def test_two_clicks_at_once_make_one_request(world, api):
    c, dash = dashboard(world, api)
    version = version_of(c.get("/").text)
    api.wait = threading.Event()
    first = threading.Thread(target=press, args=(c, version))
    first.start()
    until = time.time() + 5
    while not api.calls and time.time() < until:
        time.sleep(0.01)
    assert press(c, version).status_code == 303  # the second click returns at once
    html = c.get("/").text
    assert "Creating the audio" in html and 'http-equiv="refresh"' in html and "Create audio" not in html
    api.wait.set()
    first.join(5)
    assert press(c, version).status_code == 303 and len(api.calls) == 1  # a late click finds the file
    assert "<audio" in c.get("/").text and not dash.speech_lock.locked()


def test_an_error_stays_with_its_text_and_can_be_tried_again(world, api, caplog):
    c, dash = dashboard(world, api)
    vars(api).update(error(401, "invalid_api_key"))
    press(c)
    for _ in range(2):  # it does not vanish on a reload
        html = c.get("/").text
        assert "No audio" in html and "did not accept the API key" in html and "Create audio" in html
    assert len(api.calls) == 1 and not dash.speech_lock.locked()
    vars(api).update(status=200, body=MP3)
    press(c)
    html = c.get("/").text
    assert "<audio" in html and "did not accept" not in html


def test_the_key_is_in_no_page_header_file_or_log(world, api, caplog, capsys):
    caplog.set_level("DEBUG")
    c, dash = dashboard(world, api)
    seen = []
    for answer in (error(500, KEY), error(403, "voice_access_denied"), {"status": 200, "body": MP3}):
        vars(api).update(answer)
        r = press(c)
        seen += [str(r.headers), r.text, c.get("/").text]
    assert all(KEY not in x for x in seen) and KEY not in caplog.text and KEY not in "".join(capsys.readouterr())
    files = [p for p in world.tmp.rglob("*") if p.is_file()]
    assert any(p.suffix == ".mp3" for p in files) and all(KEY.encode() not in p.read_bytes() for p in files)
    assert KEY not in repr(dash)


def test_the_guards_cover_the_new_routes(world, api):
    c, _ = dashboard(world, api)
    version = version_of(c.get("/").text)
    assert press(c, version, headers={"Origin": "https://evil.example"}).status_code == 403
    assert press(c, version, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.get("/briefing/audio").status_code == 405 and not api.calls  # a link or an image cannot start it
    assert c.get(f"/briefing/audio/{'a' * 64}.mp3").status_code == 404
    assert c.get("/briefing/audio/..%2f..%2fdashboard-token.mp3").status_code == 404
    c, _ = dashboard(world, api, token=TOKEN)
    assert press(c, version).status_code == 401 and c.get(f"/briefing/audio/{version}.mp3").status_code == 401
    assert not api.calls


def test_a_filtered_queue_has_no_panel_and_new_matches_alone_have_one(world, api):
    c, _ = dashboard(world, api)
    assert "Daily briefing" not in c.get("/?show=needs").text and "Daily briefing" in c.get("/?show=nonsense").text
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("DELETE FROM applications")
    assert "Daily briefing" not in c.get("/").text
    with conn:
        conn.execute("INSERT INTO leads (key, source, company, title, fit, stage, first_seen, last_seen) "
                     "VALUES ('greenhouse:b:1', 'greenhouse', 'Alpha', 'Dev', 'high', 'kept', '2030-01-01', '2030-01-01')")
    conn.close()
    assert "The latest job search found one new high-fit match: Alpha." in c.get("/").text


def test_doctor_lists_it_as_optional(monkeypatch):
    def line():
        return next(c for c in onboard.checks()[0] if c.name == "elevenlabs")

    assert line().status == "OPTIONAL" and "not set" in line().value
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", VOICE)
    assert line().status == "OK" and KEY not in repr(line())
