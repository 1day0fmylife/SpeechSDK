"""Smoke test for a running SpeechKit service backed by a real model.

Streams one WAV recording (PCM16, mono, 16 kHz) through the HTTP API several times and
checks that a runner produces the same transcript after a normal finish, after an abort
in the middle of an utterance and after a session in another language. Only the standard
library is used, so the script can be pointed at a local process or at the container.

    SPEECH_TOKEN=... python scripts/smoke_real_model.py --wav sample.wav --expect слово

Run the service with SPEECH_SLOTS=1 so that every session reuses the same runner.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass, field
from typing import Any

SAMPLE_RATE = 16000


class SmokeFailure(Exception):
    """The service answered in a way that makes the rest of the run meaningless."""


@dataclass
class Transcript:
    text: str
    raw: str
    audio_ms: int
    seconds: float = 0.0
    worst_chunk: float = 0.0


@dataclass
class Report:
    failures: int = 0
    lines: list[str] = field(default_factory=list)

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.failures += 0 if ok else 1
        line = f"{'PASS' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail else "")
        self.lines.append(line)
        print(line, flush=True)


class Client:
    def __init__(self, base: str, token: str, timeout: float) -> None:
        self.base = base.rstrip("/")
        self.token = token
        self.timeout = timeout

    def call(
        self, method: str, path: str, body: bytes | None = None, content_type: str = ""
    ) -> tuple[int, Any]:
        request = urllib.request.Request(self.base + path, data=body, method=method)
        request.add_header("Authorization", "Bearer " + self.token)
        request.add_header("X-Client-Id", "smoke")
        if content_type:
            request.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, _decode(response.read())
        except urllib.error.HTTPError as error:
            return error.code, _decode(error.read())

    def expect(
        self, status: int, method: str, path: str, body: bytes | None = None, content_type: str = ""
    ) -> Any:
        got, payload = self.call(method, path, body, content_type)
        if got != status:
            raise SmokeFailure(f"{method} {path}: expected {status}, got {got} {payload}")
        return payload

    def start(self, language: str) -> str:
        body = json.dumps({"language": language}).encode()
        deadline = time.monotonic() + self.timeout
        while True:
            status, payload = self.call("POST", "/v1/sessions", body, "application/json")
            if status == 201:
                return payload["session_id"]
            if status != 429 or time.monotonic() >= deadline:
                raise SmokeFailure(f"POST /v1/sessions: {status} {payload}")
            time.sleep(0.5)

    def stream(
        self,
        pcm: bytes,
        language: str,
        chunk_bytes: int,
        report: Report | None = None,
    ) -> Transcript:
        """Send the whole recording and finish; `report` adds the idempotency checks."""
        sid = self.start(language)
        text = raw = ""
        seconds = worst = 0.0
        reply: Any = None
        chunk = b""
        seq = -1
        for seq, offset in enumerate(range(0, len(pcm), chunk_bytes)):
            chunk = pcm[offset : offset + chunk_bytes]
            began = time.monotonic()
            reply = self.expect(200, "PUT", f"/v1/sessions/{sid}/chunks/{seq}", chunk, _OCTETS)
            spent = time.monotonic() - began
            seconds += spent
            worst = max(worst, spent)
            text += reply["text_delta"]
            raw += reply["raw_delta"]
        if report is not None and reply is not None:
            again = self.expect(200, "PUT", f"/v1/sessions/{sid}/chunks/{seq}", chunk, _OCTETS)
            report.check("repeated last chunk returns the same reply", again == reply)
        final = self.expect(200, "POST", f"/v1/sessions/{sid}/finish")
        if report is not None:
            report.check(
                "final text continues the streamed deltas",
                final["text"].startswith(text) and final["raw"].startswith(raw),
            )
            again = self.expect(200, "POST", f"/v1/sessions/{sid}/finish")
            report.check("repeated finish returns the cached result", again == final)
        return Transcript(final["text"], final["raw"], final["audio_ms"], seconds, worst)

    def abandon(self, pcm: bytes, language: str, chunk_bytes: int, *, finish: bool) -> None:
        """Leave decoder state behind: feed part of the recording, then abort or finish."""
        sid = self.start(language)
        for seq, offset in enumerate(range(0, len(pcm), chunk_bytes)):
            chunk = pcm[offset : offset + chunk_bytes]
            self.expect(200, "PUT", f"/v1/sessions/{sid}/chunks/{seq}", chunk, _OCTETS)
        if finish:
            self.expect(200, "POST", f"/v1/sessions/{sid}/finish")
        else:
            self.expect(204, "DELETE", f"/v1/sessions/{sid}")


_OCTETS = "application/octet-stream"


def _decode(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode(errors="replace")


def read_pcm(path: str) -> bytes:
    with wave.open(path) as source:
        layout = (source.getnchannels(), source.getframerate(), source.getsampwidth())
        if layout != (1, SAMPLE_RATE, 2):
            raise SmokeFailure(
                f"{path}: need mono 16 kHz 16-bit PCM, got {layout}; convert with "
                "ffmpeg -i in -ac 1 -ar 16000 -sample_fmt s16 out.wav"
            )
        return source.readframes(source.getnframes())


def run(args: argparse.Namespace) -> int:
    client = Client(args.url, args.token, args.timeout)
    report = Report()
    pcm = read_pcm(args.wav)
    audio_seconds = len(pcm) / 2 / SAMPLE_RATE
    chunk_bytes = SAMPLE_RATE * 2 * args.chunk_ms // 1000
    half = pcm[: len(pcm) // 4 * 2]

    client.expect(200, "GET", "/readyz")
    capabilities = client.expect(200, "GET", "/v1/capabilities")
    print(f"service: {capabilities}")
    if not args.allow_mock:
        report.check("engine is a real model", capabilities["engine"] != "mock")
    if capabilities["slots"] != 1:
        print("note: more than one slot, sessions may not reuse the same runner")

    reference = client.stream(pcm, args.language, chunk_bytes, report)
    print(f"text: {reference.text!r}")
    print(f"raw:  {reference.raw!r}")
    report.check("transcript is not empty", bool(reference.text.strip()))
    report.check(
        "audio_ms matches the recording",
        reference.audio_ms == len(pcm) // 2 * 1000 // SAMPLE_RATE,
        f"{reference.audio_ms} ms",
    )
    lowered = reference.text.lower()
    for word in args.expect:
        report.check(f"transcript contains {word!r}", word.lower() in lowered)

    def same(name: str) -> None:
        got = client.stream(pcm, args.language, chunk_bytes)
        ok = (got.text, got.raw) == (reference.text, reference.raw)
        report.check(name, ok, "" if ok else f"got {got.text!r}")

    same("same transcript on a reused runner")
    client.abandon(half, args.language, chunk_bytes, finish=False)
    same("same transcript after an aborted session")
    others = [code for code in capabilities["languages"] if code != args.language]
    for other in others:
        client.abandon(half, other, chunk_bytes, finish=True)
        same(f"same transcript after a session in {other!r}")

    rtf = reference.seconds / audio_seconds
    print(
        f"audio {audio_seconds:.1f}s, real-time factor {rtf:.2f}, "
        f"slowest {args.chunk_ms} ms chunk {reference.worst_chunk * 1000:.0f} ms"
    )
    if args.max_rtf is not None:
        report.check(f"real-time factor below {args.max_rtf}", rtf < args.max_rtf, f"{rtf:.2f}")

    print(f"{len(report.lines) - report.failures} passed, {report.failures} failed")
    return 1 if report.failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test for a running SpeechKit service")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--token", default=os.environ.get("SPEECH_TOKEN", ""))
    parser.add_argument("--wav", required=True, help="PCM16 mono 16 kHz recording")
    parser.add_argument("--language", default="auto")
    parser.add_argument("--chunk-ms", type=int, default=320)
    parser.add_argument("--timeout", type=float, default=60.0, help="per request, seconds")
    parser.add_argument("--expect", action="append", default=[], help="word that must appear")
    parser.add_argument("--max-rtf", type=float, help="fail when processing is slower")
    parser.add_argument("--allow-mock", action="store_true", help="self-test against mock")
    args = parser.parse_args()
    if not args.token:
        parser.error("set SPEECH_TOKEN or pass --token")
    try:
        return run(args)
    except (SmokeFailure, OSError) as error:
        print(f"FAIL  {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
