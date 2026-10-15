from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from pydantic import Field

from .models import Contract, RunConfig


class Settings(Contract):
    output_dir: Path = Field(
        default_factory=lambda: Path("cases"), json_schema_extra={"default": "cases"},
    )
    run: RunConfig = Field(default_factory=RunConfig)


def load_config(path: Path | None = None, overrides: dict[str, Any] | None = None) -> Settings:
    """Defaults < TOML < CLI. TOML paths are relative to the TOML file."""
    if path is None:
        raw, base = {}, Path.cwd()
    else:
        path = path.resolve()
        with path.open("rb") as stream:
            raw = tomllib.load(stream)
        base = path.parent
    settings = Settings.model_validate(raw)
    data = settings.model_dump()
    data["output_dir"] = (base / settings.output_dir).resolve()
    for key, value in (overrides or {}).items():
        if value is None:
            continue
        if key == "output_dir":
            data[key] = Path(value).resolve()
        elif key in {"generator", "mutator", "image_builder"}:
            # A different CLI plugin must not inherit another plugin's options.
            if data["run"][key]["name"] != value:
                data["run"][key] = {"name": value, "options": {}}
        elif key == "records":
            data["run"]["generator"]["options"]["records"] = value
        elif key in {"seed", "severity"}:
            data["run"][key] = value
        else:
            raise ValueError(f"unsupported configuration override: {key}")
    return Settings.model_validate(data)
