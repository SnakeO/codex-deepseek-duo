# /// script
# requires-python = ">=3.14"
# dependencies = ["websockets>=15,<19"]
# ///
"""Refresh an existing Codex daemon after installing Duo, without stopping active chats."""

import json
import os
from pathlib import Path

import tomllib
from websockets.sync.client import unix_connect


def main():
    home = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser().resolve()
    config = home / "config.toml"
    before = tomllib.loads(config.read_text())
    if before.get("model_provider", "openai") != "openai" or before.get(
        "model_catalog_json"
    ) != str(home / "codex-deepseek-duo" / "models.json"):
        raise SystemExit("Install the macOS integration first.")
    sock = home / "app-server-control/app-server-control.sock"
    if not sock.is_socket():
        raise SystemExit("No shared Codex daemon. Start codex and open /model.")
    with unix_connect(str(sock), uri="ws://localhost/rpc", open_timeout=5, max_size=16000000) as ws:

        def rpc(n, method, params):
            ws.send(json.dumps(dict(id=n, method=method, params=params)))
            while True:
                obj = json.loads(ws.recv(timeout=12))
                if obj.get("id") == n:
                    if "error" in obj:
                        raise SystemExit(
                            f"{method} failed ({obj['error']['code']}). Check your Codex CLI version."
                        )
                    return obj["result"]

        def ready(n):
            return {"deepseek-flash", "deepseek-v4-pro"}.issubset(
                m["id"] for m in rpc(n, "model/list", {"limit": 100})["data"]
            )

        rpc(
            1,
            "initialize",
            {
                "clientInfo": {
                    "name": "codex_duo_picker",
                    "version": "0.1.0",
                    "title": "Local catalog check",
                }
            },
        )
        ws.send(json.dumps(dict(method="initialized")))
        if ready(2):
            print("The picker already has both DeepSeek models.")
            return
        if rpc(3, "modelProvider/list", {})["defaultProviderId"] != "openai":
            raise SystemExit("Another provider is active. No changes made.")
        result = rpc(4, "modelProvider/default/set", {"providerId": "openai"})
        if result["status"] != "ok" or not ready(5):
            raise SystemExit(
                "The catalog could not be refreshed. See README for restart instructions."
            )
        print("Catalog refreshed. Reopen /model in Codex.")


if __name__ == "__main__":
    main()
