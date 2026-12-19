"""Build the picker locally, without shipping a user's model cache or prompts."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import keys, providers
from .providers import DEEPSEEK

INSTRUCTIONS = (
    "You are a coding agent running inside Codex CLI. Use the available tools to help "
    "the user with their workspace. Follow repository instructions, preserve user changes, "
    "respect the sandbox and approvals, and verify changes with relevant tests. Never "
    "reveal secrets. State what you changed and what you could not verify."
)


def model_entry(slug, priority):
    """Responses API capabilities. Standard functions keep shell calls portable."""
    if slug in providers.TOKEN_MODELS:
        return providers.plan_entry(slug, model_entry(DEEPSEEK[1], priority))
    flash = slug == DEEPSEEK[0]
    return {
        "slug": slug,
        "display_name": "DeepSeek-Flash" if flash else "DeepSeek-V4-Pro",
        "description": "DeepSeek API, billed separately. "
        + ("Text and images." if flash else "Text only."),
        "priority": priority,
        "visibility": "list",
        "supported_in_api": True,
        "context_window": 1_048_576,
        "max_context_window": 1_048_576,
        "effective_context_window_percent": 95,
        "input_modalities": ["text", "image"] if flash else ["text"],
        "supports_image_detail_original": flash,
        "default_reasoning_level": "high",
        "supported_reasoning_levels": [
            {"effort": "low", "description": "Faster responses"},
            {"effort": "high", "description": "More reasoning for complex tasks"},
            {"effort": "max", "description": "Highest reasoning effort"},
        ],
        "default_reasoning_summary": "none",
        "shell_type": "shell_command",
        "apply_patch_tool_type": "freeform",
        "web_search_tool_type": "text",
        "truncation_policy": {"mode": "tokens", "limit": 10000},
        "experimental_supported_tools": [],
        "supports_search_tool": flash,
        "support_verbosity": True,
        "default_verbosity": "low",
        "prefer_websockets": False,
        "tool_mode": None,
        "node_repl_auto_review_required": True,
        "use_responses_lite": False,
        "base_instructions": INSTRUCTIONS,
        "model_messages": {"instructions_template": INSTRUCTIONS, "instructions_variables": {}},
    }


def combined(models, *, use_environment=True):
    enabled = providers.available(keys.values(use_environment=use_environment))
    original = [dict(m) for m in models if m["slug"] not in providers.MODELS]
    original.sort(key=lambda m: m.get("priority", 999))
    if not any(m.get("visibility") == "list" for m in original):
        raise ValueError("No visible Codex models. Sign in and run Codex first.")
    first = next(i for i, m in enumerate(original) if m.get("visibility") == "list")
    original[first + 1 : first + 1] = [model_entry(slug, i) for i, slug in enumerate(enabled)]
    for i, m in enumerate(original, 1):
        m["priority"] = i
    return {"models": original}


def build(home, *, use_environment=True):
    try:
        models = json.loads((home / "models_cache.json").read_bytes())["models"]
        return combined(models, use_environment=use_environment)
    except (OSError, KeyError, ValueError, TypeError):
        result = subprocess.run(
            ["codex", "debug", "models", "--bundled"],
            capture_output=True,
            timeout=20,
            env={k: v for k, v in os.environ.items() if k not in keys.KEYS},
        )
        if result.returncode:
            raise ValueError("Could not load the Codex model list. Run codex first.")
        return combined(json.loads(result.stdout)["models"], use_environment=use_environment)


def write_private(dest: Path, content: str):
    """Atomically publish with owner-only permissions."""
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=dest.parent, delete=False
    ) as f:
        f.write(content)
    try:
        os.replace(f.name, dest)
    finally:
        Path(f.name).unlink(missing_ok=True)
