import threading
import time

import pytest
from fastapi.testclient import TestClient

from speechkit.app import Config, create_app
from speechkit.backend import Text

TOKEN = "x" * 32
H = {"Authorization": "Bearer " + TOKEN}
P = {**H, "Content-Type": "application/octet-stream"}


@pytest.fixture
def c():
    with TestClient(create_app(Config(TOKEN, engine="mock", max_seconds=1))) as c:
        yield c


def start(c):
    r = c.post("/v1/sessions", json={"language": "kk"}, headers=H)
    assert r.status_code == 201
    return "/v1/sessions/" + r.json()["session_id"]


def test_auth(c):
    assert c.get("/v1/capabilities").status_code == 401
    assert c.get("/readyz").status_code == 200


def test_lifecycle(c):
    s = start(c)
    assert c.post("/v1/sessions", json={}, headers=H).status_code == 429
    p = s + "/chunks/0"
    r = c.put(p, content=b"\0" * 320, headers=P)
    assert r.status_code == 200
    assert c.put(p, content=b"\0" * 320, headers=P).json() == r.json()
    assert c.put(p, content=b"\1" * 320, headers=P).status_code == 409
    assert c.put(s + "/chunks/2", content=b"\0" * 320, headers=P).status_code == 409
    r = c.post(s + "/finish", headers=H)
    assert r.json() == {"final": True, "raw": " mock end", "text": " mock end", "audio_ms": 10}
    s = start(c)
    assert c.delete(s, headers=H).status_code == 204
    assert c.delete(s, headers=H).status_code == 204


def test_limits(c):
    s = start(c)
    p = s + "/chunks/0"
    assert c.put(p, content=b"x", headers=P).status_code == 422
    assert c.put(p, content=b"x" * 32002, headers=P).status_code == 413
    assert c.put(p, content=b"x" * 32000, headers=P).status_code == 200
    assert c.put(s + "/chunks/1", content=b"xx", headers=P).status_code == 413


def test_v4_language():
    with TestClient(create_app(Config(TOKEN, engine="mock", model="v4_rnnt"))) as c:
        assert c.post("/v1/sessions", json={"language": "kk"}, headers=H).status_code == 422


def test_independent_sessions():
    with TestClient(create_app(Config(TOKEN, engine="mock", slots=2))) as c:
        a, b = start(c), start(c)
        c.put(a + "/chunks/0", content=b"xx", headers=P)
        assert c.post(b + "/finish", headers=H).json()["text"] == ""
        assert c.post(a + "/finish", headers=H).json()["text"] == " mock end"


# ---- regression tests for abort() hardening (P2-01) ----


class BlockingRunner:
    """Fake runner that blocks inside feed/finish until released via threading.Event."""

    def __init__(self, block_feed=False, block_finish=False):
        self.n = 0
        self.block_feed = block_feed
        self.block_finish = block_finish
        self.feed_started = threading.Event()
        self.finish_started = threading.Event()
        self.feed_release = threading.Event()
        self.finish_release = threading.Event()

    def reset(self, language):
        self.n = 0

    def feed(self, pcm):
        self.feed_started.set()
        if self.block_feed and not self.feed_release.wait(timeout=5):
            raise AssertionError("feed_release not set before timeout")
        self.n += len(pcm) // 2
        return Text(" a", " a")

    def finish(self):
        if self.block_finish:
            self.finish_started.set()
            if not self.finish_release.wait(timeout=5):
                raise AssertionError("finish_release not set before timeout")
        return Text(" end", " end")

    def close(self):
        self.feed_release.set()
        self.finish_release.set()


def _app_blocking(block_feed=False, block_finish=False):
    holder = {}

    def factory():
        r = BlockingRunner(block_feed=block_feed, block_finish=block_finish)
        holder["runner"] = r
        return r

    app = create_app(Config(TOKEN, engine="mock", slots=1), factory=factory)
    return app, holder


def test_abort_during_feed():
    app, holder = _app_blocking(block_feed=True)
    with TestClient(app) as c:
        s = c.post("/v1/sessions", json={}, headers=H).json()["session_id"]
        base = f"/v1/sessions/{s}"
        store = app.state.store
        runner = holder["runner"]
        out = {}

        def work():
            try:
                out["chunk"] = c.put(base + "/chunks/0", content=b"\0" * 320, headers=P).status_code
            except BaseException as e:
                out["error"] = e

        t1 = threading.Thread(target=work)
        t1.start()
        try:
            assert runner.feed_started.wait(timeout=5)
            r = c.delete(base, headers=H)
            assert r.status_code == 409  # busy during feed
            assert store.sessions[s].busy and store.pool == []  # runner not released
        finally:
            runner.feed_release.set()
            t1.join(timeout=5)
        assert not t1.is_alive()  # thread finished
        if "error" in out:
            raise out["error"]  # propagate worker exception
        assert out["chunk"] == 200
        assert s in store.sessions and not store.sessions[s].busy and store.pool == []
        assert c.delete(base, headers=H).status_code == 204 and len(store.pool) == 1


def test_abort_during_finish():
    app, holder = _app_blocking(block_finish=True)
    with TestClient(app) as c:
        s = c.post("/v1/sessions", json={}, headers=H).json()["session_id"]
        base = f"/v1/sessions/{s}"
        store = app.state.store
        runner = holder["runner"]
        out = {}
        assert c.put(base + "/chunks/0", content=b"\0" * 320, headers=P).status_code == 200

        def work():
            try:
                out["finish"] = c.post(base + "/finish", headers=H).status_code
            except BaseException as e:
                out["error"] = e

        t1 = threading.Thread(target=work)
        t1.start()
        try:
            assert runner.finish_started.wait(timeout=5)
            r = c.delete(base, headers=H)
            assert r.status_code == 409  # busy during finish
            assert store.sessions[s].busy and store.pool == []  # runner not released
        finally:
            runner.finish_release.set()
            t1.join(timeout=5)
        assert not t1.is_alive()  # thread finished
        if "error" in out:
            raise out["error"]  # propagate worker exception
        assert out["finish"] == 200
        assert s not in store.sessions and len(store.pool) == 1  # finish released exactly once


def test_abort_expired_session():
    app = create_app(Config(TOKEN, engine="mock", slots=1))
    with TestClient(app) as c:
        s = c.post("/v1/sessions", json={}, headers=H).json()["session_id"]
        store = app.state.store
        store.sessions[s].last = time.monotonic() - store.cfg.idle - 1
        assert c.delete(f"/v1/sessions/{s}", headers=H).status_code == 204
        assert s not in store.sessions and len(store.pool) == 1


def test_abort_unknown_session():
    app = create_app(Config(TOKEN, engine="mock", slots=1))
    with TestClient(app) as c:
        assert c.delete("/v1/sessions/nope", headers=H).status_code == 204
        assert len(app.state.store.pool) == 1


def test_abort_releases_runner():
    app = create_app(Config(TOKEN, engine="mock", slots=1))
    with TestClient(app) as c:
        s = c.post("/v1/sessions", json={}, headers=H).json()["session_id"]
        store = app.state.store
        assert store.pool == []  # slot held while active
        assert c.delete(f"/v1/sessions/{s}", headers=H).status_code == 204
        assert len(store.pool) == 1  # slot available again
        assert c.post("/v1/sessions", json={}, headers=H).status_code == 201


def test_abort_does_not_double_release():
    app = create_app(Config(TOKEN, engine="mock", slots=1))
    with TestClient(app) as c:
        s = c.post("/v1/sessions", json={}, headers=H).json()["session_id"]
        store = app.state.store
        runner = store.sessions[s].runner
        assert c.delete(f"/v1/sessions/{s}", headers=H).status_code == 204
        assert c.delete(f"/v1/sessions/{s}", headers=H).status_code == 204  # second delete no-op
        assert store.pool == [runner]  # not duplicated
        assert len(store.pool) == 1 and s not in store.sessions


def test_abort_at_idle_boundary(monkeypatch):
    # Reproduce original race deterministically: session NOT expired on first
    # store.expire() in abort(), then TTL expires before the original second
    # store.expire() inside store.get(). Original abort would raise 404;
    # hardened abort calls store.expire() once -> 204. (P2-01)
    app = create_app(Config(TOKEN, engine="mock", slots=1))
    with TestClient(app) as c:
        s = c.post("/v1/sessions", json={}, headers=H).json()["session_id"]
        store = app.state.store
        s_obj = store.sessions[s]
        real_expire = store.expire
        calls = []

        def spy_expire():
            calls.append(1)
            if len(calls) >= 2:  # original store.get -> store.expire
                s_obj.last = time.monotonic() - store.cfg.idle - 1  # TTL expires in between
            return real_expire()

        monkeypatch.setattr(store, "expire", spy_expire)
        assert s in store.sessions  # not expired before request
        r = c.delete(f"/v1/sessions/{s}", headers=H)
        assert r.status_code == 204  # no unexpected 404
        assert s not in store.sessions and len(store.pool) == 1
        assert len(calls) == 1  # only one cleanup; no re-expire race
