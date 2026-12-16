"""Read the same simple KEY=value file as claude-deepseek-duo, without shell evaluation."""

import os
from pathlib import Path


def values(*, use_environment=True):
    path = Path(os.environ.get("DUO_ENV_FILE", "~/.config/duo/env")).expanduser()
    result = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, eq, val = line.strip().partition("=")
            if eq and not name.startswith("#"):
                result[name.removeprefix("export ").strip()] = val.strip().strip("'\x22")
    if use_environment and os.environ.get("DEEPSEEK_API_KEY"):
        result["DEEPSEEK_API_KEY"] = os.environ["DEEPSEEK_API_KEY"]
    return result
