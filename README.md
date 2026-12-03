# SpeechSDK

Переиспользуемый on-premise ASR-сервис и клиентские SDK для ArlanPhone, ArlanMeet, Guardian и других приложений. Версия 0.1.0 — MVP, не production-ready.

## Возможности
- GigaAM-v4 RNN-T и GigaAM Multilingual-v2 RNN-T через сменный backend.
- Потоковая передача PCM16 mono 16 kHz через последовательные HTTP-запросы.
- Изолированное состояние декодера на сессию, лимит одновременных сессий, idle timeout, ограничение длительности и размера пакета.
- Надёжность inference: deadline на каждый вызов, повреждённый runner выбраковывается и не возвращается в пул, слот восстанавливается пересозданием; реальный backend изолирован в дочернем процессе, который убивается при зависании. `/readyz` не считает неисправные слоты готовыми.
- Идемпотентный `finish`: финальный результат хранится в ограниченном TTL-кеше и возвращается при повторном запросе без повторного inference.
- Go SDK и TypeScript SDK (только доверенный сервер) с типизированными ошибками `SpeechError` (код, HTTP-статус, Retry-After, retryable).
- Mock backend для проверки протокола без весов.
- Bearer-аутентификация, отсутствие хранения аудио и транскриптов на диске сервисом.

## Запуск mock
Создайте .env с SPEECH_TOKEN (случайный секрет не менее 32 символов), затем docker compose up --build. По умолчанию порт 8080 привязан к loopback. Mock не распознаёт речь, выдаёт тестовые строки.

## Реальная модель
Установите SPEECH_ENGINE=gigaam, SPEECH_MODEL=multilingual_v2_rnnt (или v4_rnnt), SPEECH_DEVICE=cpu. GigaAM закреплён полным SHA upstream (по умолчанию `e9bbf2e773eedd217c6f0d3b89b9728c41332b7d`, переопределяется build-arg GIGAAM_REF), torch/torchaudio — build-args TORCH_VERSION/TORCHAUDIO_VERSION. При первом запуске может потребоваться загрузка весов. Для CUDA потребуется отдельно валидированный CUDA runtime и GPU-конфигурация. Для air-gapped подготовьте зависимости и кеш моделей заранее, проверьте хеши и лицензии. Реальные модели, GPU и изоляция состояния на реальных весах пока не проверены.

## Зависимости
Единый источник — `pyproject.toml` + `uv.lock`. Docker собирает окружение через `uv sync --locked --no-dev`; параллельные requirements-файлы удалены. Локально: `uv sync --locked`.

## API
Все /v1 endpoints требуют Authorization: Bearer <token>. Машиночитаемый контракт — `api/openapi.yaml` (генерируется `uv run python scripts/export_openapi.py`, дрейф проверяется в CI).

| Method | Path | Назначение |
|---|---|---|
| GET | /healthz | Liveness |
| GET | /readyz | Readiness (503, пока нет здоровых слотов) |
| GET | /v1/capabilities | Формат и поддерживаемые языки |
| POST | /v1/sessions | JSON language: auto/ru/en/kk |
| PUT | /v1/sessions/{id}/chunks/{seq} | application/octet-stream PCM16LE |
| POST | /v1/sessions/{id}/finish | Финальная транскрипция (идемпотентна в пределах TTL) |
| DELETE | /v1/sessions/{id} | Отмена |

Последовательность начинается с 0; следующий номер берётся из next_seq. Повтор последнего пакета с идентичными байтами идемпотентен. Один пакет не более 32000 байт (1 секунда); рекомендуется 320 мс = 10240 байт.

Повторный `finish` после потери ответа возвращает кешированный результат в течение `SPEECH_RESULT_TTL_SECONDS` (по умолчанию 60); после истечения TTL — 404. Опциональный заголовок `X-Client-Id` фиксирует владельца сессии: операции и повторный finish доступны только с тем же значением (иначе 403/404). При общем токене это лишь advisory-изоляция, не авторизация.

Коды ошибок: 429 — нет свободного слота (см. Retry-After), 409 — конфликт состояния/номера пакета, 503 `inference_timeout` — превышен deadline inference (`SPEECH_INFERENCE_TIMEOUT_SECONDS`, по умолчанию 30), runner выбракован и восстанавливается. 403 — несовпадение владельца сессии. В MVP один процесс, без горизонтального масштабирования без session affinity.

## Интеграция
- ArlanPhone: Go core захватывает разрешённый PCM, декодирует G.711/G.722/Opus, выполняет resampling до 16 kHz и передаёт через Go SDK. QML отображает text_delta, заменяет текст финальным результатом. При обрыве сети повторите finish с тем же ClientID в пределах TTL.
- ArlanMeet: backend подписывается на разрешённые медиадорожки, декодирует и отправляет отдельный поток на говорящего; серверное приложение передаёт субтитры участникам. Не смешивать дорожки, не помещать сервисный токен в браузер.
- Guardian: единый сервис ASR для внутренних приложений, интеграция через защищённый API gateway.

Включать транскрипцию только с соответствующим разрешением и информированием участников. Использовать TLS/mTLS, ограничивать сетевой доступ, разделять арендаторов через gateway; общий токен не обеспечивает межклиентскую изоляцию на уровне авторизации.

## Тесты и CI
CI (`.github/workflows/ci.yml`): pytest, ruff, pyright, `go vet` + `go test -race`, strict tsc + vitest, `uv lock --check`, дрейф OpenAPI, сборка mock-образа.

Локально:
```
uv sync --locked
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run pyright

(cd sdk/go && go vet ./... && go test -race ./...)

(cd sdk/typescript && npm ci && npm run typecheck && npm test)
```

TypeScript SDK требует Node.js >= 20.3 (AbortSignal.any); пользовательский AbortSignal объединяется со стандартным 30-секундным timeout.

## Следующие шаги
См. TASKS.md. Лицензия собственных исходников — MIT (`LICENSE`, `license = "MIT"` в pyproject.toml); условия upstream GigaAM, зависимостей и весов проверяются отдельно.