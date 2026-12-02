"""Engine boundary; one runner is exclusively leased to one utterance."""
from dataclasses import dataclass
from typing import Protocol
import os

@dataclass
class Text:
    raw: str = ''
    e2e: str = ''

class Runner(Protocol):
    def reset(self, language: str) -> None: ...
    def feed(self, pcm: bytes) -> Text: ...
    def finish(self) -> Text: ...

class GigaRunner:
    def __init__(self, model: str, device: str, context: int, cache: str):
        import gigaam
        import torch
        self.torch = torch
        self.model = model
        self.runner = gigaam.load_model(model, device=device, download_root=cache,
                                       streaming=True, future_context_ms=context)

    def reset(self, language: str) -> None:
        self.runner.set_language(None if language == 'auto' or self.model == 'v4_rnnt' else language)

    @staticmethod
    def convert(result) -> Text:
        return Text(raw=result['raw'].text, e2e=result['e2e'].text)

    def feed(self, pcm: bytes) -> Text:
        import numpy as np
        samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768.0
        return self.convert(self.runner.transcribe_partial(self.torch.from_numpy(samples)))

    def finish(self) -> Text:
        return self.convert(self.runner.flush())

class MockRunner:
    """Deterministic protocol fixture; never performs speech recognition."""
    def reset(self, language: str) -> None:
        self.n = 0
    def feed(self, pcm: bytes) -> Text:
        self.n += len(pcm) // 2
        return Text(' mock', ' mock')
    def finish(self) -> Text:
        return Text(' end', ' end')
