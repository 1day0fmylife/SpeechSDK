# Roadmap

## Сделано (итерация 2, ревью PR #1)
- [x] P1-01/02: deadline inference, выбраковка повреждённых runner'ов (invalidate), восстановление слотов пересозданием, процессная изоляция GigaAM с kill по таймауту, readiness без неисправных слотов.
- [x] P1-03: идемпотентный finish с TTL-кешем и привязкой к владельцу (X-Client-Id).
- [x] P1-04: Docker на `uv sync --locked`; requirements-файлы удалены; GigaAM SHA и torch/torchaudio закреплены build-args.
- [x] P2-02/03: SpeechError в Go/TS SDK, Retry-After, объединение AbortSignal с timeout, Node >= 20.3.
- [x] P2-04: минимальный CI (pytest, ruff, pyright, go vet/test -race, tsc, vitest, uv lock --check, OpenAPI drift, docker build).
- [x] P3-01/02: версионированный api/openapi.yaml, типизация, Pydantic response models, ruff format.
- [x] Регрессионные тесты: ошибки reset/feed/finish, таймаут и восстановление, потеря ответа и повторный finish, владелец сессии, TTL.

## Сделано (итерация 3, реальные веса на CPU, 8 декабря 2026)
- [x] P0: real-model smoke test на CPU для `v4_rnnt` и `multilingual_v2_rnnt` на закреплённом SHA upstream — локально и в контейнере из `compose.yaml`; `scripts/smoke_real_model.py`. Изоляция состояния при отмене, смене языка и повторном использовании runner'а подтверждена; восстановление слота после `kill -9` и после зависания процесса модели подтверждено. MD5 обоих checkpoint'ов совпали с таблицей upstream. Цифры — в README, раздел «Что проверено».
- [x] Образ с реальным движком собирается (раньше в CI и локально собирался только mock); torch по умолчанию ставится CPU-сборкой через build-arg TORCH_INDEX_URL.

## Осталось
- [ ] P0: real-model smoke test на CUDA; казахская и английская речь; контексты 160 и 640 мс; несколько слотов одновременно; лицензия весов.
- [ ] P1: сбой процесса модели отдаёт клиенту 500 `internal_error`, который SDK не считают retryable, хотя слот восстанавливается за 4–12 с. Нужен типизированный 503 с Retry-After, как у `inference_timeout`. `ProcessRunner._call` пропускает наружу `ConnectionResetError` вместо `RunnerError`.
- [ ] P1: загрузка весов при старте: лимит 600 с не настраивается, в upstream нет сетевого таймаута, неполный файл блокирует следующие запуски (`Model checksum failed`). Варианты: настраиваемый лимит, отдельный шаг подготовки тома, удаление файла с неверной суммой.
- [ ] P1: прогрев модели при создании runner'а: первый пакет после загрузки обрабатывается до 1,3 с на `multilingual_v2_rnnt`.
- [ ] P2: при зависании процесса модели ответ 503 приходит через deadline + 5 с (ожидание после SIGTERM в `ProcessRunner.close`).
- [ ] P0: полноценная авторизация клиентов: отдельные credentials, tenant/session owner на уровне токенов, RBAC/scopes, mTLS, квоты. X-Client-Id при общем токене — advisory-изоляция, не защита.
- [ ] P0: проверить WER RU/KZ/EN, code-switching, G.711/G.722/Opus, RTF, задержки и потребление памяти.
- [ ] P1: полный lock GPU-группы (gigaam/torch в uv.lock вместо build-args), digest базовых образов, воспроизводимые offline/air-gapped builds, SBOM.
- [ ] P1: dependency audit (pip-audit/Trivy) и real-model smoke в CI на выделенных CPU/GPU runners.
- [ ] P1: пакетирование Go SDK, npm SDK, gRPC bidirectional, WebSocket через gateway, C++ adapter.
- [ ] P1: GPU/ONNX runtime, метрики, backpressure.
- [ ] P1: integration PRs ArlanPhone/ArlanMeet с opt-in, отдельными медиадорожками и UI.
- [ ] P2: batch transcription, diarization, timestamps, словари и дообучение.