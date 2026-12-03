"""Regenerate api/openapi.yaml; CI fails if the committed contract drifts."""

from pathlib import Path

import yaml

from speechkit.app import Config, create_app


def main() -> None:
    app = create_app(Config("x" * 32, engine="mock"))
    schema = app.openapi()
    target = Path(__file__).resolve().parents[1] / "api" / "openapi.yaml"
    target.parent.mkdir(exist_ok=True)
    target.write_text(yaml.safe_dump(schema, sort_keys=True, allow_unicode=True))


if __name__ == "__main__":
    main()
