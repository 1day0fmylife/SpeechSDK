import asyncio
import hmac
import logging
import os
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from functools import partial
from typing import Annotated, Any, Literal
from uuid import uuid4

import anyio
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .backend import MockRunner, Runner, Text, make_giga_process_runner

log = logging.getLogger("speechkit")

MAX_CACHED_RESULTS = 1024


@dataclass(frozen=True)
class Config:
    token: str
    engine: str = "gigaam"
    model: str = "multilingual_v2_rnnt"
    device: str = "cpu"
    context: int = 320
    slots: int = 1
    cache: str = "/models"
    idle: int = 30
    max_seconds: int = 900
    inference_timeout: int = 30
    result_ttl: int = 60

    def __post_init__(self) -> None:
        if len(self.token) < 32:
            raise ValueError("SPEECH_TOKEN must have at least 32 characters")
        if self.engine not in ("mock", "gigaam"):
            raise ValueError("invalid engine")
        if self.model not in ("v4_rnnt", "multilingual_v2_rnnt"):
            raise ValueError("invalid model")
        if self.context not in (160, 320, 640):
            raise ValueError("invalid context")
        if (
            not 1 <= self.slots <= 16
            or not 5 <= self.idle <= 600
            or not 1 <= self.max_seconds <= 3600
        ):
            raise ValueError("invalid limits")
        if not 1 <= self.inference_timeout <= 600 or not 1 <= self.result_ttl <= 3600:
            raise ValueError("invalid timeouts")

    @classmethod
    def env(cls) -> "Config":
        return cls(
            token=os.environ.get("SPEECH_TOKEN", ""),
            engine=os.getenv("SPEECH_ENGINE", "gigaam"),
            model=os.getenv("SPEECH_MODEL", "multilingual_v2_rnnt"),
            device=os.getenv("SPEECH_DEVICE", "cpu"),
            context=int(os.getenv("SPEECH_CONTEXT_MS", "320")),
            slots=int(os.getenv("SPEECH_SLOTS", "1")),
            cache=os.getenv("SPEECH_CACHE", "/models"),
            idle=int(os.getenv("SPEECH_IDLE_SECONDS", "30")),
            max_seconds=int(os.getenv("SPEECH_MAX_SECONDS", "900")),
            inference_timeout=int(os.getenv("SPEECH_INFERENCE_TIMEOUT_SECONDS", "30")),
            result_ttl=int(os.getenv("SPEECH_RESULT_TTL_SECONDS", "60")),
        )


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: Literal["auto", "ru", "en", "kk"] = "auto"
    sample_rate: Literal[16000] = 16000
    encoding: Literal["pcm_s16le"] = "pcm_s16le"


class Status(BaseModel):
    status: str


class Capabilities(BaseModel):
    engine: str
    model: str
    context_ms: int
    slots: int
    sample_rate: int
    encoding: str
    max_seconds: int
    languages: list[str]


class Started(BaseModel):
    session_id: str
    next_seq: int
    model: str
    engine: str


class ChunkReply(BaseModel):
    seq: int
    next_seq: int
    raw_delta: str
    text_delta: str
    final: bool = False


class FinishReply(BaseModel):
    final: bool = True
    raw: str
    text: str
    audio_ms: int


@dataclass
class Session:
    runner: Runner
    owner: str = ""
    last: float = field(default_factory=time.monotonic)
    started: float = field(default_factory=time.monotonic)
    samples: int = 0
    seq: int = 0
    busy: bool = True
    raw: str = ""
    e2e: str = ""
    last_packet: bytes = b""
    last_reply: ChunkReply | None = None


@dataclass
class CachedResult:
    owner: str
    reply: FinishReply
    created: float


class Store:
    """Runner lifecycle: pool = AVAILABLE, leased = BUSY, discarded = UNHEALTHY,
    replacement being created = RECOVERING. Unhealthy runners never re-enter the pool."""

    def __init__(self, cfg: Config, factory: Callable[[], Runner]) -> None:
        self.cfg = cfg
        self.factory = factory
        self.pool: list[Runner] = []
        self.sessions: dict[str, Session] = {}
        self.results: OrderedDict[str, CachedResult] = OrderedDict()
        self.recovering = 0
        self._recovery_tasks: set[asyncio.Task[None]] = set()

    def release(self, sid: str) -> None:
        session = self.sessions.pop(sid, None)
        if session is not None:
            self.pool.append(session.runner)

    def invalidate(self, sid: str, reason: str) -> None:
        session = self.sessions.pop(sid, None)
        if session is None:
            return
        log.warning("runner invalidated: %s", reason)
        with suppress(Exception):
            session.runner.close()
        self.recovering += 1
        task = asyncio.create_task(self._recover())
        self._recovery_tasks.add(task)
        task.add_done_callback(self._recovery_tasks.discard)

    async def _recover(self) -> None:
        delay = 1.0
        try:
            while True:
                try:
                    runner = await anyio.to_thread.run_sync(self.factory)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("runner recovery failed")
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30.0)
                    continue
                self.pool.append(runner)
                return
        finally:
            self.recovering -= 1

    async def shutdown(self) -> None:
        for task in list(self._recovery_tasks):
            task.cancel()
        await asyncio.gather(*list(self._recovery_tasks), return_exceptions=True)
        for runner in self.pool:
            with suppress(Exception):
                runner.close()
        self.sessions.clear()
        self.pool.clear()
        self.results.clear()

    def expire(self) -> None:
        now = time.monotonic()
        for sid, s in list(self.sessions.items()):
            if not s.busy and (
                now - s.last >= self.cfg.idle
                or now - s.started >= self.cfg.max_seconds + self.cfg.idle
            ):
                self.release(sid)
        while self.results:
            sid, cached = next(iter(self.results.items()))
            if now - cached.created >= self.cfg.result_ttl:
                del self.results[sid]
            else:
                break
        while len(self.results) > MAX_CACHED_RESULTS:
            self.results.popitem(last=False)

    def get(self, sid: str, owner: str) -> Session:
        self.expire()
        session = self.sessions.get(sid)
        if session is None:
            raise HTTPException(404, "session_not_found")
        if session.owner != owner:
            raise HTTPException(403, "session_owner_mismatch")
        if session.busy:
            raise HTTPException(409, "session_busy")
        return session


async def limited_body(request: Request, maximum: int) -> bytes:
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > maximum:
            raise HTTPException(413, "audio_too_large")
        data.extend(part)
    if not data or len(data) % 2:
        raise HTTPException(422, "invalid_pcm")
    return bytes(data)


def create_app(
    config: Config | None = None, factory: Callable[[], Runner] | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = config or Config.env()
        make = factory or (
            MockRunner
            if cfg.engine == "mock"
            else lambda: make_giga_process_runner(
                cfg.model, cfg.device, cfg.context, cfg.cache, cfg.inference_timeout
            )
        )
        store = app.state.store = Store(cfg, make)
        for _ in range(cfg.slots):
            store.pool.append(await anyio.to_thread.run_sync(make))

        async def sweep() -> None:
            while True:
                await asyncio.sleep(1)
                store.expire()

        task = asyncio.create_task(sweep())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await store.shutdown()

    app = FastAPI(
        title="SpeechKit",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def state(request: Request) -> Store:
        return request.app.state.store

    async def auth(request: Request, authorization: Annotated[str, Header()] = "") -> None:
        expected = "Bearer " + state(request).cfg.token
        if not hmac.compare_digest(authorization.encode(), expected.encode()):
            raise HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})

    secured = [Depends(auth)]

    async def infer(
        store: Store, sid: str, session: Session, method: Callable[..., Any], *args: Any
    ) -> Any:
        """Run one inference call under a deadline; any failure discards the runner.

        abandon_on_cancel lets the request return even if the worker thread is stuck;
        the discarded runner is never reused, and the real backend additionally runs
        in a child process that is killed on its own deadline.
        """
        session.busy = True
        try:
            with anyio.fail_after(store.cfg.inference_timeout):
                return await anyio.to_thread.run_sync(
                    partial(method, *args), abandon_on_cancel=True
                )
        except TimeoutError:
            store.invalidate(sid, "inference_timeout")
            raise HTTPException(503, "inference_timeout", headers={"Retry-After": "1"}) from None
        except BaseException as exc:
            store.invalidate(sid, type(exc).__name__)
            raise
        finally:
            session.busy = False

    @app.get("/healthz", response_model=Status)
    async def health() -> Status:
        return Status(status="ok")

    @app.get("/readyz", response_model=Status)
    async def ready(request: Request) -> Status:
        store = state(request)
        if not store.pool and not store.sessions:
            raise HTTPException(503, "not_ready")
        return Status(status="ready")

    @app.get("/v1/capabilities", dependencies=secured, response_model=Capabilities)
    async def capabilities(request: Request) -> Capabilities:
        cfg = state(request).cfg
        return Capabilities(
            engine=cfg.engine,
            model=cfg.model,
            context_ms=cfg.context,
            slots=cfg.slots,
            sample_rate=16000,
            encoding="pcm_s16le",
            max_seconds=cfg.max_seconds,
            languages=["auto", "ru", "en"]
            + (["kk"] if cfg.model == "multilingual_v2_rnnt" else []),
        )

    @app.post("/v1/sessions", status_code=201, dependencies=secured, response_model=Started)
    async def start(
        body: Start, request: Request, x_client_id: Annotated[str, Header()] = ""
    ) -> Started:
        store = state(request)
        store.expire()
        if body.language == "kk" and store.cfg.model == "v4_rnnt":
            raise HTTPException(422, "language_not_supported")
        if not store.pool:
            raise HTTPException(429, "capacity_exhausted", headers={"Retry-After": "1"})
        sid = uuid4().hex
        session = Session(runner=store.pool.pop(), owner=x_client_id)
        store.sessions[sid] = session
        await infer(store, sid, session, session.runner.reset, body.language)
        session.last = session.started = time.monotonic()
        return Started(session_id=sid, next_seq=0, model=store.cfg.model, engine=store.cfg.engine)

    @app.put("/v1/sessions/{sid}/chunks/{seq}", dependencies=secured, response_model=ChunkReply)
    async def chunk(
        sid: str,
        seq: int,
        request: Request,
        x_client_id: Annotated[str, Header()] = "",
    ) -> ChunkReply:
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/octet-stream":
            raise HTTPException(415, "expected_octet_stream")
        pcm = b""
        with anyio.move_on_after(5) as scope:
            pcm = await limited_body(request, 32000)
        if scope.cancel_called:
            raise HTTPException(408, "body_timeout")
        store = state(request)
        session = store.get(sid, x_client_id)
        if seq == session.seq - 1 and seq >= 0:
            if pcm != session.last_packet:
                raise HTTPException(409, "sequence_payload_mismatch")
            session.last = time.monotonic()
            assert session.last_reply is not None
            return session.last_reply
        if seq != session.seq:
            raise HTTPException(409, "unexpected_sequence")
        if session.samples + len(pcm) // 2 > store.cfg.max_seconds * 16000:
            raise HTTPException(413, "session_audio_limit")
        result: Text = await infer(store, sid, session, session.runner.feed, pcm)
        session.raw += result.raw
        session.e2e += result.e2e
        session.samples += len(pcm) // 2
        session.seq += 1
        reply = ChunkReply(
            seq=seq,
            next_seq=session.seq,
            raw_delta=result.raw,
            text_delta=result.e2e,
        )
        session.last_packet = pcm
        session.last_reply = reply
        session.last = time.monotonic()
        return reply

    @app.post("/v1/sessions/{sid}/finish", dependencies=secured, response_model=FinishReply)
    async def finish(
        sid: str, request: Request, x_client_id: Annotated[str, Header()] = ""
    ) -> FinishReply:
        store = state(request)
        store.expire()
        cached = store.results.get(sid)
        if cached is not None and cached.owner == x_client_id:
            return cached.reply
        session = store.get(sid, x_client_id)
        result: Text = (
            await infer(store, sid, session, session.runner.finish) if session.samples else Text()
        )
        reply = FinishReply(
            raw=session.raw + result.raw,
            text=session.e2e + result.e2e,
            audio_ms=session.samples * 1000 // 16000,
        )
        store.release(sid)
        store.results[sid] = CachedResult(owner=x_client_id, reply=reply, created=time.monotonic())
        store.expire()
        return reply

    @app.delete("/v1/sessions/{sid}", status_code=204, dependencies=secured)
    async def abort(sid: str, request: Request, x_client_id: Annotated[str, Header()] = "") -> None:
        store = state(request)
        store.expire()
        session = store.sessions.get(sid)
        if session is not None:
            if session.owner != x_client_id:
                raise HTTPException(403, "session_owner_mismatch")
            if session.busy:
                raise HTTPException(409, "session_busy")
            store.release(sid)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.error("request failed: %s", type(exc).__name__)
        return JSONResponse(status_code=500, content={"detail": "internal_error"})

    return app


app = create_app()
