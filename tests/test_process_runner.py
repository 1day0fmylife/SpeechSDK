"""ProcessRunner: deadline enforcement with child-process kill (review P1-01)."""

import time

import pytest

from speechkit.backend import (
    InferenceTimeout,
    MockRunner,
    ProcessRunner,
    RunnerError,
    Text,
)


class HangRunner:
    def reset(self, language):
        pass

    def feed(self, pcm):
        time.sleep(30)
        return Text()

    def finish(self):
        return Text()

    def close(self):
        pass


def make_hang():
    return HangRunner()


def make_mock():
    return MockRunner()


def make_boom():
    raise RuntimeError("model load failed")


class ErrorRunner:
    def reset(self, language):
        raise RuntimeError("reset failed")

    def feed(self, pcm):
        return Text()

    def finish(self):
        return Text()

    def close(self):
        pass


def make_error():
    return ErrorRunner()


def test_roundtrip():
    runner = ProcessRunner(make_mock, call_timeout=10)
    try:
        runner.reset("auto")
        assert runner.feed(b"\0" * 320) == Text(" mock", " mock")
        assert runner.finish() == Text(" end", " end")
    finally:
        runner.close()


def test_init_failure():
    with pytest.raises(RunnerError, match="model load failed"):
        ProcessRunner(make_boom, load_timeout=10)


def test_call_timeout_kills_child():
    runner = ProcessRunner(make_hang, call_timeout=1)
    with pytest.raises(InferenceTimeout):
        runner.feed(b"\0" * 320)
    assert runner._process.exitcode is not None
    with pytest.raises(RunnerError):
        runner.feed(b"\0" * 320)


def test_backend_error_propagates():
    runner = ProcessRunner(make_error, call_timeout=10)
    try:
        with pytest.raises(RunnerError, match="reset failed"):
            runner.reset("auto")
    finally:
        runner.close()


def test_closed_runner_rejects_calls():
    runner = ProcessRunner(make_mock, call_timeout=10)
    runner.close()
    with pytest.raises(RunnerError):
        runner.finish()
