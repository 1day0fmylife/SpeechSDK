import { afterEach, describe, expect, it, vi } from 'vitest';
import { SpeechClient, SpeechError, type Session } from './client';

function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });
}

function stubFetch(response: Response | (() => Response)) {
  const fn = vi.fn(async () => (typeof response === 'function' ? response() : response));
  vi.stubGlobal('fetch', fn);
  return fn;
}

const session: Session = { session_id: 'abc', next_seq: 0, model: 'multilingual_v2_rnnt', engine: 'mock' };

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('SpeechClient', () => {
  it('start sends bearer auth and parses the session', async () => {
    const fetchMock = stubFetch(json(201, session));
    const client = new SpeechClient('http://srv/', 'tok');
    const s = await client.start('ru');
    expect(s.session_id).toBe('abc');
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('http://srv/v1/sessions');
    expect(init.method).toBe('POST');
    expect((init.headers as Record<string, string>)['Authorization']).toBe('Bearer tok');
    expect(init.body).toBe(JSON.stringify({ language: 'ru' }));
  });

  it('send advances next_seq', async () => {
    stubFetch(json(200, { seq: 0, next_seq: 1, raw_delta: ' a', text_delta: ' a', final: false }));
    const client = new SpeechClient('http://srv', 'tok');
    const s = { ...session };
    const d = await client.send(s, new ArrayBuffer(320));
    expect(d.next_seq).toBe(1);
    expect(s.next_seq).toBe(1);
  });

  it('finish returns the final result and abort resolves on 204', async () => {
    stubFetch(() => json(200, { raw: 'r', text: 't', audio_ms: 10, final: true }));
    const client = new SpeechClient('http://srv', 'tok');
    const r = await client.finish(session);
    expect(r.text).toBe('t');
    stubFetch(new Response(null, { status: 204 }));
    expect(await client.abort(session)).toBeUndefined();
  });

  it('throws SpeechError with code, retry-after and retryable on 429', async () => {
    stubFetch(json(429, { detail: 'capacity_exhausted' }, { 'Retry-After': '2' }));
    const client = new SpeechClient('http://srv', 'tok');
    const err = await client.start().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(SpeechError);
    const se = err as SpeechError;
    expect(se.statusCode).toBe(429);
    expect(se.code).toBe('capacity_exhausted');
    expect(se.retryAfterMs).toBe(2000);
    expect(se.retryable).toBe(true);
  });

  it('marks sequence conflicts as non-retryable', async () => {
    stubFetch(json(409, { detail: 'unexpected_sequence' }));
    const client = new SpeechClient('http://srv', 'tok');
    const err = (await client.start().catch((e: unknown) => e)) as SpeechError;
    expect(err.code).toBe('unexpected_sequence');
    expect(err.retryable).toBe(false);
    expect(err.retryAfterMs).toBe(0);
  });

  it('handles non-JSON error bodies', async () => {
    stubFetch(new Response('boom', { status: 500, statusText: 'Internal Server Error' }));
    const client = new SpeechClient('http://srv', 'tok');
    const err = (await client.start().catch((e: unknown) => e)) as SpeechError;
    expect(err.statusCode).toBe(500);
    expect(err.code).toBe('');
    expect(err.message).toBe('Internal Server Error');
  });

  it('sends X-Client-Id when configured', async () => {
    const fetchMock = stubFetch(json(201, session));
    const client = new SpeechClient('http://srv', 'tok', 'app-a');
    await client.start();
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.headers as Record<string, string>)['X-Client-Id']).toBe('app-a');
  });

  it('always applies a timeout signal and merges a user signal', async () => {
    const fetchMock = stubFetch(() => json(201, session));
    const client = new SpeechClient('http://srv', 'tok');
    await client.start();
    const [, defaultInit] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(defaultInit.signal).toBeInstanceOf(AbortSignal);
    expect(defaultInit.signal!.aborted).toBe(false);

    const controller = new AbortController();
    await client.start('auto', controller.signal);
    const [, mergedInit] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(mergedInit.signal).toBeInstanceOf(AbortSignal);
    expect(mergedInit.signal!.aborted).toBe(false);
    controller.abort();
    expect(mergedInit.signal!.aborted).toBe(true);
  });

  it('propagates an already-aborted user signal', async () => {
    stubFetch(() => {
      throw new DOMException('aborted', 'AbortError');
    });
    const client = new SpeechClient('http://srv', 'tok');
    const controller = new AbortController();
    controller.abort();
    await expect(client.start('auto', controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
  });
});