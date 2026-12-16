"""Start an isolated local router and a Codex CLI process that uses it."""

import json
import os
import secrets
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from . import catalog, keys
from .router import Server


def codex_home():
    return Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser().resolve()


def child_env():
    env = os.environ.copy()
    env.pop("DEEPSEEK_API_KEY", None)
    return env


def check_login():
    p = subprocess.run(
        ["codex", "login", "status"], capture_output=True, text=True, timeout=15, env=child_env()
    )
    if p.returncode or "using chatgpt" not in (p.stdout + p.stderr).lower():
        raise ValueError("Sign in with ChatGPT using 'codex login' before starting Duo.")


def settings(base, path):
    return f"openai_base_url = {json.dumps(base)}\nmodel_catalog_json = {json.dumps(str(path))}\n"


@contextmanager
def session(home):
    """Put the per-run URL in a private profile, never in the process arguments."""
    models = catalog.build(home)
    with TemporaryDirectory(dir=home, prefix="codex-duo-") as temp, Server() as server:
        path = Path(temp) / "models.json"
        name = "codex-duo-" + secrets.token_hex(12)
        profile = home / (name + ".config.toml")
        catalog.write_private(path, json.dumps(models))
        catalog.write_private(profile, settings(server.base, path) + 'model_provider = "openai"\n')
        thread = Thread(target=server.serve_forever, daemon=True)
        try:
            thread.start()
            yield name
        finally:
            if thread.is_alive():
                server.shutdown()
                thread.join()
            profile.unlink(missing_ok=True)


def run(args):
    if args in (["--install-macos"], ["--uninstall-macos"]):
        from .macos import manage

        manage(args[0][2:].split("-")[0])
        return 0
    if args and args[0] in ("-h", "--help"):
        print("codex-duo [Codex options] | --install-macos | --uninstall-macos", flush=True)
    if args and args[0] in ("app-server", "debug", "agents"):
        raise ValueError("Use plain codex for server, debug and agents commands.")
    if args and args[0] in ("-h", "--help", "--version", "-V", "login", "logout"):
        return subprocess.call(["codex", *args], env=child_env())
    if any(
        a.split("=", 1)[0]
        in ("--remote", "--cloud", "--profile", "-p", "--oss", "--ignore-user-config")
        for a in args
    ):
        raise ValueError(
            "Duo uses its own local Codex profile. Omit remote, cloud, OSS and profile overrides."
        )
    check_login()
    if not keys.values().get("DEEPSEEK_API_KEY"):
        raise ValueError("Set DEEPSEEK_API_KEY or put it in ~/.config/duo/env.")
    with session(codex_home()) as profile:
        # Keep a process-local catalog out of the long-running shared daemon.
        cmd = ["codex", "--profile", profile]
        if "--no-daemon" not in args and (
            not args or args[0] not in ("exec", "review", "app-server", "debug")
        ):
            cmd.append("--no-daemon")
        return subprocess.call([*cmd, *args], env=child_env())


def main():
    try:
        return run(sys.argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"codex-duo: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
