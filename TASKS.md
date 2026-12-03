# Roadmap
- [ ] P0: закрепить SHA upstream, хеши весов и полный lock зависимостей; real-model smoke test для обеих моделей.
- [ ] P0: проверить reset/flush и отсутствие утечки состояния при отмене, ошибке и повторном использовании runner.
- [ ] P0: определить аутентификацию клиентов, владельца сессии, TLS/mTLS и правила разрешённого захвата речи.
- [ ] P0: проверить WER RU/KZ/EN, code-switching, G.711/G.722/Opus, RTF, задержки и потребление памяти.
- [ ] P1: пакетирование Go SDK, npm SDK, gRPC bidirectional, WebSocket через gateway, C++ adapter.
- [ ] P1: GPU/ONNX runtime, метрики, backpressure, CI, SBOM, воспроизводимые offline builds.
- [ ] P1/P2-02: единый источник зависимостей `pyproject.toml` + `uv.lock`; Docker `uv sync --locked --no-dev` либо `uv export --locked --no-dev --no-emit-project --format requirements-txt`; отказаться от параллельного pip/requirements; зафиксировать GigaAM, PyTorch, `hatchling`, веса и их хеши/лицензии.
- [ ] P1: integration PRs ArlanPhone/ArlanMeet с opt-in, отдельными медиадорожками и UI.
- [ ] P2: batch transcription, diarization, timestamps, словари и дообучение.
