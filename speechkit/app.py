import asyncio
import hmac
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

import anyio
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from pydantic import BaseModel, ConfigDict
from .backend import GigaRunner, MockRunner, Runner, Text

log = logging.getLogger('speechkit')

@dataclass(frozen=True)
class Config:
    token: str
    engine: str = 'gigaam'
    model: str = 'multilingual_v2_rnnt'
    device: str = 'cpu'
    context: int = 320
    slots: int = 1
    cache: str = '/models'
    idle: int = 30
    max_seconds: int = 900
    def __post_init__(self):
        if len(self.token) < 32: raise ValueError('SPEECH_TOKEN must have at least 32 characters')
        if self.engine not in ('mock', 'gigaam'): raise ValueError('invalid engine')
        if self.model not in ('v4_rnnt', 'multilingual_v2_rnnt'): raise ValueError('invalid model')
        if self.context not in (160, 320, 640): raise ValueError('invalid context')
        if not 1 <= self.slots <= 16 or not 5 <= self.idle <= 600 or not 1 <= self.max_seconds <= 3600:
            raise ValueError('invalid limits')
    @classmethod
    def env(cls):
        return cls(token=os.environ.get('SPEECH_TOKEN',''), engine=os.getenv('SPEECH_ENGINE','gigaam'),
            model=os.getenv('SPEECH_MODEL','multilingual_v2_rnnt'), device=os.getenv('SPEECH_DEVICE','cpu'),
            context=int(os.getenv('SPEECH_CONTEXT_MS','320')), slots=int(os.getenv('SPEECH_SLOTS','1')),
            cache=os.getenv('SPEECH_CACHE','/models'), idle=int(os.getenv('SPEECH_IDLE_SECONDS','30')),
            max_seconds=int(os.getenv('SPEECH_MAX_SECONDS','900')))

class Start(BaseModel):
    model_config = ConfigDict(extra='forbid')
    language: Literal['auto','ru','en','kk'] = 'auto'
    sample_rate: Literal[16000] = 16000
    encoding: Literal['pcm_s16le'] = 'pcm_s16le'

@dataclass
class Session:
    runner: Runner
    last: float = field(default_factory=time.monotonic)
    started: float = field(default_factory=time.monotonic)
    samples: int = 0
    seq: int = 0
    busy: bool = True
    raw: str = ''
    e2e: str = ''
    last_packet: bytes = b''
    last_reply: dict = field(default_factory=dict)

class Store:
    def __init__(self, cfg):
        self.cfg = cfg
        self.pool: list[Runner] = []
        self.sessions: dict[str,Session] = {}
    def release(self, sid):
        session = self.sessions.pop(sid, None)
        if session: self.pool.append(session.runner)
    def expire(self):
        now = time.monotonic()
        for sid,s in list(self.sessions.items()):
            if not s.busy and (now-s.last >= self.cfg.idle or now-s.started >= self.cfg.max_seconds + self.cfg.idle):
                self.release(sid)
    def get(self, sid):
        self.expire()
        s = self.sessions.get(sid)
        if not s: raise HTTPException(404,'session_not_found')
        if s.busy: raise HTTPException(409,'session_busy')
        return s

async def limited_body(request: Request, maximum: int) -> bytes:
    data = bytearray()
    async for part in request.stream():
        if len(data)+len(part)>maximum: raise HTTPException(413,'audio_too_large')
        data.extend(part)
    if not data or len(data)%2: raise HTTPException(422,'invalid_pcm')
    return bytes(data)

def create_app(config: Config | None = None, factory=None):
    @asynccontextmanager
    async def lifespan(app):
        cfg = config or Config.env()
        store = app.state.store = Store(cfg)
        make = factory or (MockRunner if cfg.engine == 'mock' else lambda: GigaRunner(cfg.model,cfg.device,cfg.context,cfg.cache))
        for _ in range(cfg.slots): store.pool.append(await anyio.to_thread.run_sync(make))
        async def sweep():
            while True:
                await asyncio.sleep(1)
                store.expire()
        task = asyncio.create_task(sweep())
        try: yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError): await task
            store.sessions.clear(); store.pool.clear()
    app = FastAPI(title='SpeechKit',version='0.1.0',lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
    def state(request: Request): return request.app.state.store
    async def auth(request: Request, authorization: str = Header(default='')):
        expected = 'Bearer '+state(request).cfg.token
        if not hmac.compare_digest(authorization.encode(),expected.encode()):
            raise HTTPException(401,'unauthorized',headers={'WWW-Authenticate':'Bearer'})
    secured = [Depends(auth)]
    @app.get('/healthz')
    async def health(): return {'status':'ok'}
    @app.get('/readyz')
    async def ready(request: Request):
        store=state(request)
        if not store.pool and not store.sessions: raise HTTPException(503,'not_ready')
        return {'status':'ready'}
    @app.get('/v1/capabilities',dependencies=secured)
    async def capabilities(request: Request):
        cfg=state(request).cfg
        return {'engine':cfg.engine,'model':cfg.model,'context_ms':cfg.context,'slots':cfg.slots,
                'sample_rate':16000,'encoding':'pcm_s16le','max_seconds':cfg.max_seconds,
                'languages':['auto','ru','en']+(['kk'] if cfg.model=='multilingual_v2_rnnt' else [])}
    @app.post('/v1/sessions',status_code=201,dependencies=secured)
    async def start(body: Start, request: Request):
        store=state(request); store.expire()
        if body.language=='kk' and store.cfg.model=='v4_rnnt': raise HTTPException(422,'language_not_supported')
        if not store.pool: raise HTTPException(429,'capacity_exhausted',headers={'Retry-After':'1'})
        sid=uuid4().hex; s=Session(store.pool.pop()); store.sessions[sid]=s
        try:
            await anyio.to_thread.run_sync(s.runner.reset,body.language)
        except BaseException:
            store.release(sid); raise
        s.busy=False; s.last=time.monotonic(); s.started=s.last
        return {'session_id':sid,'next_seq':0,'model':store.cfg.model,'engine':store.cfg.engine}
    @app.put('/v1/sessions/{sid}/chunks/{seq}',dependencies=secured)
    async def chunk(sid: str, seq: int, request: Request):
        if request.headers.get('content-type','').split(';')[0].strip().lower()!='application/octet-stream':
            raise HTTPException(415,'expected_octet_stream')
        with anyio.move_on_after(5) as scope:
            pcm=await limited_body(request,32000)
        if scope.cancel_called: raise HTTPException(408,'body_timeout')
        store=state(request); s=store.get(sid)
        if seq == s.seq-1 and seq >= 0:
            if pcm != s.last_packet: raise HTTPException(409,'sequence_payload_mismatch')
            s.last=time.monotonic(); return s.last_reply
        if seq != s.seq: raise HTTPException(409,'unexpected_sequence')
        if s.samples+len(pcm)//2 > store.cfg.max_seconds*16000:
            raise HTTPException(413,'session_audio_limit')
        s.busy=True
        try:
            result=await anyio.to_thread.run_sync(s.runner.feed,pcm)
            s.raw+=result.raw; s.e2e+=result.e2e; s.samples+=len(pcm)//2; s.seq+=1
            reply={'seq':seq,'next_seq':s.seq,'raw_delta':result.raw,'text_delta':result.e2e,'final':False}
            s.last_packet=pcm; s.last_reply=reply; s.last=time.monotonic(); return reply
        except BaseException:
            store.release(sid); raise
        finally: s.busy=False
    @app.post('/v1/sessions/{sid}/finish',dependencies=secured)
    async def finish(sid: str, request: Request):
        store=state(request); s=store.get(sid); s.busy=True
        try:
            result=await anyio.to_thread.run_sync(s.runner.finish) if s.samples else Text()
            return {'final':True,'raw':s.raw+result.raw,'text':s.e2e+result.e2e,'audio_ms':s.samples*1000//16000}
        finally: store.release(sid)
    @app.delete('/v1/sessions/{sid}',status_code=204,dependencies=secured)
    async def abort(sid: str, request: Request):
        store=state(request); store.expire()
        session=store.sessions.get(sid)
        if session is not None:
            if session.busy: raise HTTPException(409,'session_busy')
            store.release(sid)
    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        from fastapi.responses import JSONResponse
        log.error('request failed: %s',type(exc).__name__)
        return JSONResponse(status_code=500,content={'detail':'internal_error'})
    return app

app = create_app()
