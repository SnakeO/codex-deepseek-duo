"""Read the same simple KEY=value file as claude-deepseek-duo, without shell evaluation."""

import os
from pathlib import Path
from .providers import KEYS, PLAN


def values(*, use_environment=True):
    path = Path(os.environ.get("DUO_ENV_FILE", "~/.config/duo/env")).expanduser()
    result = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, eq, val = line.strip().partition("=")
            if eq and not name.startswith("#"):
                result[name.removeprefix("export ").strip()] = val.strip().strip("'\x22")
    plan = path.with_name("token-plan.env")
    if not os.environ.get("DUO_ENV_FILE") and plan.is_file():
        for line in plan.read_text().splitlines():
            name, _, value = line.partition("=")
            if name == PLAN:
                result[name] = value.strip().strip("'\"")
    if use_environment:
        result.update({name: os.environ[name] for name in KEYS if os.environ.get(name)})
    return result
