"""Engine boundary; one runner is exclusively leased to one utterance."""

from __future__ import annotations

import multiprocessing as mp
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from multiprocessing.connection import Connection
from typing import Any, Protocol


class RunnerError(RuntimeError):
    """The runner failed and must not be returned to the pool."""


class InferenceTimeout(TimeoutError):
    """The runner exceeded its deadline and was killed or discarded."""


@dataclass
class Text:
    raw: str = ""
    e2e: str = ""


class Runner(Protocol):
    def reset(self, language: str) -> None: ...
    def feed(self, pcm: bytes) -> Text: ...
    def finish(self) -> Text: ...
    def close(self) -> None: ...


class GigaRunner:
    def __init__(self, model: str, device: str, context: int, cache: str) -> None:
        import gigaam  # pyright: ignore[reportMissingImports]
        import torch  # pyright: ignore[reportMissingImports]

        self.torch = torch
        self.model = model
        self.runner = gigaam.load_model(
            model, device=device, download_root=cache, streaming=True, future_context_ms=context
        )

    def reset(self, language: str) -> None:
        self.runner.set_language(
            None if language == "auto" or self.model == "v4_rnnt" else language
        )

    @staticmethod
    def convert(result: Any) -> Text:
        return Text(raw=result["raw"].text, e2e=result["e2e"].text)

    def feed(self, pcm: bytes) -> Text:
        import numpy as np  # pyright: ignore[reportMissingImports]

        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        return self.convert(self.runner.transcribe_partial(self.torch.from_numpy(samples)))

    def finish(self) -> Text:
        return self.convert(self.runner.flush())

    def close(self) -> None:
        pass


class MockRunner:
    """Deterministic protocol fixture; never performs speech recognition."""

    def reset(self, language: str) -> None:
        self.n = 0

    def feed(self, pcm: bytes) -> Text:
        self.n += len(pcm) // 2
        return Text(" mock", " mock")

    def finish(self) -> Text:
        return Text(" end", " end")

    def close(self) -> None:
        pass


def _worker_main(conn: Connection, factory: Callable[[], Runner]) -> None:
    try:
        runner = factory()
    except BaseException as exc:
        conn.send(("init", repr(exc)))
        conn.close()
        return
    conn.send(("init", None))
    while True:
        try:
            op, argument = conn.recv()
        except (EOFError, OSError):
            break
        try:
            if op == "reset":
                runner.reset(argument)
                reply: Any = None
            elif op == "feed":
                reply = runner.feed(argument)
            elif op == "finish":
                reply = runner.finish()
            else:
                raise RunnerError(f"unknown op: {op}")
            conn.send(("ok", reply))
        except BaseException as exc:
            try:
                conn.send(("error", repr(exc)))
            except (EOFError, OSError):
                break
    runner.close()
    conn.close()


class ProcessRunner:
    """Runs a runner in a child process so a hung backend can be killed on deadline."""

    def __init__(
        self,
        factory: Callable[[], Runner],
        *,
        load_timeout: float = 600.0,
        call_timeout: float = 30.0,
    ) -> None:
        self._call_timeout = call_timeout
        ctx = mp.get_context("spawn")
        self._conn, child_conn = ctx.Pipe()
        self._process = ctx.Process(target=_worker_main, args=(child_conn, factory), daemon=True)
        self._process.start()
        child_conn.close()
        if not self._conn.poll(load_timeout):
            self.close()
            raise InferenceTimeout("runner load timed out")
        _, detail = self._conn.recv()
        if detail is not None:
            self.close()
            raise RunnerError(f"runner init failed: {detail}")

    def _call(self, op: str, argument: Any = None) -> Any:
        if self._process.exitcode is not None:
            raise RunnerError("runner process is dead")
        self._conn.send((op, argument))
        if not self._conn.poll(self._call_timeout):
            self.close()
            raise InferenceTimeout(f"{op} timed out after {self._call_timeout}s")
        try:
            status, payload = self._conn.recv()
        except EOFError as exc:
            self.close()
            raise RunnerError("runner process died") from exc
        if status == "error":
            raise RunnerError(payload)
        return payload

    def reset(self, language: str) -> None:
        self._call("reset", language)

    def feed(self, pcm: bytes) -> Text:
        return self._call("feed", pcm)

    def finish(self) -> Text:
        return self._call("finish")

    def close(self) -> None:
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=5)
            if self._process.is_alive():
                self._process.kill()
                self._process.join(timeout=5)
        self._conn.close()


def _make_giga_runner(model: str, device: str, context: int, cache: str) -> GigaRunner:
    return GigaRunner(model, device, context, cache)


def make_giga_process_runner(
    model: str, device: str, context: int, cache: str, call_timeout: float
) -> ProcessRunner:
    return ProcessRunner(
        partial(_make_giga_runner, model, device, context, cache), call_timeout=call_timeout
    )
