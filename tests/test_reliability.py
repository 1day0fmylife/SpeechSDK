"""Regression tests: runner failure isolation, recovery, inference deadlines,
idempotent finish and session ownership (review P1-01..03, P2-01)."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from speechkit.app import Config, create_app
from speechkit.backend import MockRunner, Text

TOKEN = "x" * 32
H = {"Authorization": "Bearer " + TOKEN}
P = {**H, "Content-Type": "application/octet-stream"}


class FailingRunner:
    def __init__(self, fail_reset=False, fail_feed=False, fail_finish=False):
        self.fail_reset = fail_reset
        self.fail_feed = fail_feed
        self.fail_finish = fail_finish

    def reset(self, language):
        if self.fail_reset:
            raise RuntimeError("reset failed")

    def feed(self, pcm):
        if self.fail_feed:
            raise RuntimeError("feed failed")
        return Text(" a", " a")

    def finish(self):
        if self.fail_finish:
            raise RuntimeError("finish failed")
        return Text(" end", " end")

    def close(self):
        pass


class HangingRunner:
    def __init__(self):
        self.release = threading.Event()
        self.entered = threading.Event()

    def reset(self, language):
        pass

    def feed(self, pcm):
        self.entered.set()
        self.release.wait(timeout=10)
        return Text()

    def finish(self):
        return Text()

    def close(self):
        self.release.set()


class CountingRunner(MockRunner):
    def __init__(self):
        self.finish_calls = 0

    def finish(self):
        self.finish_calls += 1
        return super().finish()


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met before timeout")


def make_queue_app(runners, **cfg_kwargs):
    """Factory serves runners in order; the last one repeats."""
    queue = list(runners)
    created = []

    def factory():
        runner = queue.pop(0) if len(queue) > 1 else queue[0]
        created.append(runner)
        return runner

    app = create_app(Config(TOKEN, engine="mock", **cfg_kwargs), factory=factory)
    return app, created


def start_session(c, headers=None):
    r = c.post("/v1/sessions", json={}, headers=headers or H)
    assert r.status_code == 201
    return "/v1/sessions/" + r.json()["session_id"]


def test_reset_error_invalidates_and_recovers():
    broken = FailingRunner(fail_reset=True)
    app, created = make_queue_app([broken, MockRunner()])
    with TestClient(app, raise_server_exceptions=False) as c:
        store = app.state.store
        r = c.post("/v1/sessions", json={}, headers=H)
        assert r.status_code == 500
        assert store.sessions == {}
        assert broken not in store.pool
        wait_for(lambda: len(store.pool) == 1)
        assert store.pool[0] is not broken
        assert store.recovering == 0
        assert c.post("/v1/sessions", json={}, headers=H).status_code == 201


def test_feed_error_invalidates_and_recovers():
    broken = FailingRunner(fail_feed=True)
    app, _ = make_queue_app([broken, MockRunner()])
    with TestClient(app, raise_server_exceptions=False) as c:
        store = app.state.store
        s = start_session(c)
        assert c.put(s + "/chunks/0", content=b"\0" * 320, headers=P).status_code == 500
        assert store.sessions == {}
        assert broken not in store.pool
        assert c.post(s + "/finish", headers=H).status_code == 404
        wait_for(lambda: len(store.pool) == 1)
        assert c.post("/v1/sessions", json={}, headers=H).status_code == 201


def test_finish_error_invalidates_and_recovers():
    broken = FailingRunner(fail_finish=True)
    app, _ = make_queue_app([broken, MockRunner()])
    with TestClient(app, raise_server_exceptions=False) as c:
        store = app.state.store
        s = start_session(c)
        assert c.put(s + "/chunks/0", content=b"\0" * 320, headers=P).status_code == 200
        assert c.post(s + "/finish", headers=H).status_code == 500
        assert store.sessions == {}
        assert store.results == {}
        assert broken not in store.pool
        assert c.post(s + "/finish", headers=H).status_code == 404
        wait_for(lambda: len(store.pool) == 1)
        assert c.post("/v1/sessions", json={}, headers=H).status_code == 201


def test_feed_timeout_discards_runner_and_service_recovers():
    hung = HangingRunner()
    app, _ = make_queue_app([hung, MockRunner()], inference_timeout=1)
    with TestClient(app, raise_server_exceptions=False) as c:
        store = app.state.store
        s = start_session(c)
        try:
            r = c.put(s + "/chunks/0", content=b"\0" * 320, headers=P)
            assert r.status_code == 503
            assert r.json()["detail"] == "inference_timeout"
            assert r.headers["Retry-After"] == "1"
            assert store.sessions == {}
            assert hung not in store.pool
            wait_for(lambda: len(store.pool) == 1)
            assert c.get("/readyz").status_code == 200
            assert c.post("/v1/sessions", json={}, headers=H).status_code == 201
        finally:
            hung.release.set()


def test_readyz_excludes_unhealthy_runner():
    gate = threading.Event()
    broken = FailingRunner(fail_feed=True)

    def slow_factory():
        gate.wait(timeout=5)
        return MockRunner()

    queue = [broken]

    def factory():
        if queue:
            return queue.pop(0)
        return slow_factory()

    app = create_app(Config(TOKEN, engine="mock"), factory=factory)
    with TestClient(app, raise_server_exceptions=False) as c:
        s = start_session(c)
        assert c.put(s + "/chunks/0", content=b"\0" * 320, headers=P).status_code == 500
        assert app.state.store.recovering == 1
        assert c.get("/readyz").status_code == 503
        gate.set()
        wait_for(lambda: len(app.state.store.pool) == 1)
        assert c.get("/readyz").status_code == 200


def test_finish_is_idempotent_and_releases_runner():
    runner = CountingRunner()
    app, _ = make_queue_app([runner])
    with TestClient(app, raise_server_exceptions=False) as c:
        store = app.state.store
        s = start_session(c)
        assert c.put(s + "/chunks/0", content=b"\0" * 320, headers=P).status_code == 200
        r1 = c.post(s + "/finish", headers=H)
        assert r1.status_code == 200
        r2 = c.post(s + "/finish", headers=H)
        assert r2.status_code == 200
        assert r1.json() == r2.json()
        assert runner.finish_calls == 1
        assert store.pool == [runner]
        assert c.post("/v1/sessions", json={}, headers=H).status_code == 201


def test_finish_retry_requires_same_owner():
    app, _ = make_queue_app([MockRunner()])
    ha = {**H, "X-Client-Id": "app-a"}
    hb = {**H, "X-Client-Id": "app-b"}
    with TestClient(app, raise_server_exceptions=False) as c:
        s = start_session(c, ha)
        pa = {**P, "X-Client-Id": "app-a"}
        assert c.put(s + "/chunks/0", content=b"\0" * 320, headers=pa).status_code == 200
        assert c.post(s + "/finish", headers=ha).status_code == 200
        assert c.post(s + "/finish", headers=hb).status_code == 404
        assert c.post(s + "/finish", headers=H).status_code == 404
        assert c.post(s + "/finish", headers=ha).status_code == 200


def test_operations_require_session_owner():
    app, _ = make_queue_app([MockRunner()])
    ha = {**H, "X-Client-Id": "app-a"}
    hb = {**H, "X-Client-Id": "app-b"}
    pb = {**P, "X-Client-Id": "app-b"}
    with TestClient(app, raise_server_exceptions=False) as c:
        s = start_session(c, ha)
        assert c.put(s + "/chunks/0", content=b"\0" * 320, headers=pb).status_code == 403
        assert c.post(s + "/finish", headers=hb).status_code == 403
        assert c.delete(s, headers=hb).status_code == 403
        assert c.delete(s, headers=ha).status_code == 204


def test_finish_cache_expires_after_ttl():
    app, _ = make_queue_app([MockRunner()], result_ttl=1)
    with TestClient(app, raise_server_exceptions=False) as c:
        store = app.state.store
        s = start_session(c)
        sid = s.rsplit("/", 1)[1]
        assert c.put(s + "/chunks/0", content=b"\0" * 320, headers=P).status_code == 200
        assert c.post(s + "/finish", headers=H).status_code == 200
        assert sid in store.results
        store.results[sid].created -= 2
        assert c.post(s + "/finish", headers=H).status_code == 404
        assert sid not in store.results


def test_recovery_retries_until_factory_succeeds():
    attempts = []
    broken = FailingRunner(fail_reset=True)

    def factory():
        attempts.append(1)
        n = len(attempts)
        if n == 1:
            return broken
        if n < 4:
            raise RuntimeError("model load failed")
        return MockRunner()

    app = create_app(Config(TOKEN, engine="mock"), factory=factory)
    with TestClient(app, raise_server_exceptions=False) as c:
        store = app.state.store
        assert c.post("/v1/sessions", json={}, headers=H).status_code == 500
        wait_for(lambda: len(store.pool) == 1, timeout=15)
        assert len(attempts) >= 4
        assert c.post("/v1/sessions", json={}, headers=H).status_code == 201


@pytest.mark.parametrize("op", ["reset", "feed", "finish"])
def test_failed_runner_never_reused(op):
    broken = FailingRunner(
        fail_reset=op == "reset", fail_feed=op == "feed", fail_finish=op == "finish"
    )
    app, _ = make_queue_app([broken, MockRunner()])
    with TestClient(app, raise_server_exceptions=False) as c:
        store = app.state.store
        r = c.post("/v1/sessions", json={}, headers=H)
        if op == "reset":
            assert r.status_code == 500
        else:
            s = "/v1/sessions/" + r.json()["session_id"]
            if op == "finish":
                assert c.put(s + "/chunks/0", content=b"\0" * 320, headers=P).status_code == 200
            target = s + "/finish" if op == "finish" else s + "/chunks/0"
            call = (
                c.post(target, headers=H)
                if op == "finish"
                else c.put(target, content=b"\0" * 320, headers=P)
            )
            assert call.status_code == 500
        wait_for(lambda: len(store.pool) == 1)
        assert all(runner is not broken for runner in store.pool)
        s2 = start_session(c)
        assert c.put(s2 + "/chunks/0", content=b"\0" * 320, headers=P).status_code == 200
        assert c.post(s2 + "/finish", headers=H).status_code == 200
