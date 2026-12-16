"""Optional launchd integration for the normal Codex picker on macOS."""

import ctypes
import http.client
import json
import os
import plistlib
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import tomllib

from . import catalog, keys
from .cli import check_login, codex_home, settings
from .router import Server

LABEL = "local.codex-deepseek-duo"
MARKER = "# Managed by codex-deepseek-duo"
DOMAIN = f"gui/{os.getuid()}" if sys.platform == "darwin" else ""


def launch_agent(root, port):
    return {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-E", "-s", "-m", "codex_duo.macos", "serve"],
        "WorkingDirectory": str(Path(__file__).resolve().parent.parent),
        "EnvironmentVariables": {"CODEX_HOME": str(root.parent)},
        "Sockets": {
            "Listener": {
                "SockNodeName": "127.0.0.1",
                "SockServiceName": str(port),
                "SockFamily": "IPv4",
                "SockType": "stream",
                "SockPassive": True,
            }
        },
    }


def serve():
    root = codex_home() / "codex-deepseek-duo"
    params = json.loads((root / "endpoint.json").read_bytes())
    fds = ctypes.POINTER(ctypes.c_int)()
    count = ctypes.c_size_t()
    rc = ctypes.CDLL(None).launch_activate_socket(
        b"Listener", ctypes.byref(fds), ctypes.byref(count)
    )
    if rc or count.value != 1:
        raise RuntimeError("Expected one socket from launchd")
    with socket.socket(fileno=fds[0]) as listener:
        if listener.getsockname() != ("127.0.0.1", params["port"]):
            raise RuntimeError("Unexpected launchd address")
        with Server(listener=listener, prefix=params["prefix"]) as srv:
            srv.serve_forever()


def health(params):
    client = http.client.HTTPConnection("127.0.0.1", params["port"], timeout=5)
    try:
        client.request("GET", "/" + params["prefix"] + "/health")
        return client.getresponse().status == 204
    finally:
        client.close()


def configure(text, params, models):
    old = tomllib.loads(text)
    if (
        old.get("model_provider", "openai") != "openai"
        or "openai_base_url" in old
        or "model_catalog_json" in old
    ):
        raise ValueError("Existing provider or catalog configured. No changes made.")
    url = f"http://127.0.0.1:{params['port']}/{params['prefix']}"
    result = MARKER + "\n" + settings(url, models) + text
    if tomllib.loads(result) != old | dict(openai_base_url=url, model_catalog_json=str(models)):
        raise ValueError("Unable to verify new settings.")
    return result


def unconfigure(text, params, models):
    cfg = tomllib.loads(text)
    expected = f"http://127.0.0.1:{params['port']}/{params['prefix']}"
    if cfg.get("openai_base_url") != expected or cfg.get("model_catalog_json") != str(models):
        raise ValueError("Routing settings changed. Leaving your files and service in place.")
    updated = cfg.copy()
    del updated["openai_base_url"], updated["model_catalog_json"]
    if cfg.get("model") in catalog.DEEPSEEK:
        del updated["model"]
        if updated.get("model_reasoning_effort") == "max":
            del updated["model_reasoning_effort"]
    remove = cfg.keys() - updated.keys()
    # Only top-level keys belong to Duo. Profiles can have identically named keys.
    lines = text.splitlines(keepends=True)
    kept = []
    for i, line in enumerate(lines):
        if line.lstrip().startswith("["):
            kept.extend(lines[i:])
            break
        if line.strip() != MARKER and line.partition("=")[0].strip() not in remove:
            kept.append(line)
    new = "".join(kept)
    if tomllib.loads(new) != updated:
        raise ValueError("Unable to remove just the Duo settings. Nothing changed.")
    return new


def manage(action):
    if not DOMAIN:
        raise ValueError("The persistent setup requires macOS.")
    home = codex_home()
    config = home / "config.toml"
    root = home / "codex-deepseek-duo"
    plist = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")
    models = root / "models.json"
    endpoint = root / "endpoint.json"
    if config.is_symlink() or root.is_symlink() or plist.is_symlink():
        raise ValueError("Refusing to replace a symlink.")
    original = config.read_bytes() if config.exists() else b""
    text = original.decode()

    def save(s):
        if (config.read_bytes() if config.exists() else b"") != original:
            raise ValueError("Codex configuration changed during setup.")
        catalog.write_private(config, s)

    if action == "uninstall":
        params = json.loads(endpoint.read_bytes())
        if plistlib.loads(plist.read_bytes()).get("Label") != LABEL:
            raise ValueError("Unexpected launch agent. No changes made.")
        new = unconfigure(text, params, models)
        save(new)
        try:
            subprocess.run(["launchctl", "bootout", DOMAIN + "/" + LABEL], check=True)
        except (OSError, subprocess.CalledProcessError):
            if (
                subprocess.run(
                    ["launchctl", "print", DOMAIN + "/" + LABEL], capture_output=True
                ).returncode
                == 0
            ):
                if config.read_bytes() == new.encode():
                    catalog.write_private(config, text)
                raise
        for path in (plist, models, endpoint):
            path.unlink(missing_ok=True)
        print("Duo removed. The private pre-install backup stays in", root)
        return
    if action != "install":
        raise ValueError("Expected install or uninstall.")
    check_login()
    if os.environ.get("DUO_ENV_FILE") or not (Path.home() / ".config/duo/env").is_file():
        raise ValueError("Persistent setup needs DEEPSEEK_API_KEY in ~/.config/duo/env.")
    if not keys.values(use_environment=False).get("DEEPSEEK_API_KEY"):
        raise ValueError("Missing DEEPSEEK_API_KEY in ~/.config/duo/env.")
    if any(p.exists() for p in (plist, models, endpoint)):
        raise ValueError("Duo installation files already exist. Leaving them in place.")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        params = {"port": sock.getsockname()[1], "prefix": secrets.token_hex(32)}
    new = configure(text, params, models)
    data = catalog.build(home)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    plist.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_private(root / ("before-" + str(time.time_ns()) + ".toml"), text)
    loaded = False
    try:
        catalog.write_private(models, json.dumps(data))
        catalog.write_private(endpoint, json.dumps(params))
        catalog.write_private(plist, plistlib.dumps(launch_agent(root, params["port"])).decode())
        subprocess.run(["launchctl", "bootstrap", DOMAIN, str(plist)], check=True)
        loaded = True
        if not health(params):
            raise ValueError("Duo router failed its health check.")
        save(new)
    except Exception:
        if loaded:
            subprocess.run(["launchctl", "bootout", DOMAIN + "/" + LABEL], check=False)
        for path in (plist, models, endpoint):
            path.unlink(missing_ok=True)
        raise
    print("Installed. Start Codex and open /model. See README for refreshing a cached picker.")


if __name__ == "__main__" and sys.argv[1:] == ["serve"]:
    serve()
