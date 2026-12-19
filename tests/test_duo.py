import http.client
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import tomllib
from compression import zstd

from codex_duo import catalog, cli, keys, macos, router

MODELS = [{"slug": "gpt-test", "priority": 1, "visibility": "list", "display_name": "GPT"}]
PARAMS = {"prefix": "example-route", "port": 19875}
AUTH = {
    "Authorization": "Bearer example-openai-secret",
    "Cookie": "dummy",
    "ChatGPT-Account-ID": "test",
}
FILE_VALUES = {"DEEPSEEK_API_KEY": "example-provider-secret"}


class TempCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name)
        self.cache = self.home / "models_cache.json"
        self.cache.write_text(json.dumps({"models": MODELS}))
        env = patch.dict(
            os.environ,
            {
                "HOME": t.name,
                "CODEX_HOME": t.name,
                "DUO_ENV_FILE": str(self.home / "env"),
                "DEEPSEEK_API_KEY": FILE_VALUES["DEEPSEEK_API_KEY"],
                "ALIBABA_TOKEN_PLAN_API_KEY": "",
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def test_picker(self):
        initial = self.cache.read_bytes()
        merged = catalog.build(self.home)
        self.assertEqual([m["slug"] for m in merged["models"]], ["gpt-test", *catalog.DEEPSEEK])
        self.assertEqual(catalog.combined(merged["models"]), merged)
        self.assertEqual(self.cache.read_bytes(), initial)
        self.assertEqual(merged["models"][1]["input_modalities"], ["text", "image"])
        self.assertEqual(merged["models"][2]["input_modalities"], ["text"])

    def test_blank_home(self):
        self.cache.unlink()
        with patch("subprocess.run") as proc:
            proc.return_value.returncode = 0
            proc.return_value.stdout = json.dumps({"models": MODELS})
            self.assertEqual(len(catalog.build(self.home)["models"]), 3)
            self.assertEqual(proc.call_args.args[0], ["codex", "debug", "models", "--bundled"])

    def test_cleanup_even_on_failure(self):
        with self.assertRaisesRegex(RuntimeError, "cancel"):
            with cli.session(self.home) as name:
                profile = self.home / (name + ".config.toml")
                self.assertEqual(profile.stat().st_mode & 0o777, 0o600)
                cfg = tomllib.loads(profile.read_text())
                self.assertTrue(Path(cfg["model_catalog_json"]).is_file())
                raise RuntimeError("cancel")
        self.assertEqual(list(self.home.iterdir()), [self.cache])

    def test_secret_source(self):
        (self.home / "env").write_text(
            "export DEEPSEEK_API_KEY='file-value'\n# ignore\nOTHER=abc=def\n"
        )
        os.environ["DEEPSEEK_API_KEY"] = "env-value"
        self.assertEqual(keys.values()["DEEPSEEK_API_KEY"], "env-value")
        self.assertEqual(keys.values(use_environment=False)["DEEPSEEK_API_KEY"], "file-value")
        self.assertEqual(keys.values()["OTHER"], "abc=def")
        self.assertNotIn("DEEPSEEK_API_KEY", cli.child_env())

    def test_cli(self):
        with (
            patch.object(cli, "check_login"),
            patch.object(keys, "values", return_value=FILE_VALUES),
            patch("subprocess.call", return_value=8) as call,
        ):
            self.assertEqual(cli.run(["resume", "my-chat"]), 8)
            args = call.call_args.args[0]
            self.assertIn("--no-daemon", args)
            self.assertEqual(args[-2:], ["resume", "my-chat"])
            self.assertNotIn("DEEPSEEK_API_KEY", call.call_args.kwargs["env"])
            self.assertNotIn("127.0.0.1", str(args))

    def test_install_undo_preserves_changes(self):
        original = 'model = "gpt-test"\n# keep\n[tui]\ncolor = true\n'
        stamp = self.home / "catalog.json"
        new = macos.configure(original, PARAMS, stamp)
        self.assertEqual(
            macos.unconfigure(new + "foo = 9\n", PARAMS, stamp), original + "foo = 9\n"
        )
        with self.assertRaises(ValueError):
            macos.configure(new, PARAMS, stamp)
        with self.assertRaises(ValueError):
            macos.unconfigure(new, dict(PARAMS, port=11111), stamp)
        with self.assertRaises(ValueError):
            macos.configure('model_provider = "another"\n', PARAMS, stamp)

    def test_uninstall_keeps_profile_model(self):
        profile = '[profiles.other]\nmodel = "gpt-test"\nmodel_reasoning_effort = "high"\n'
        selected = 'model = "deepseek-flash"\nmodel_reasoning_effort = "max"\n'
        stamp = self.home / "catalog.json"
        installed = macos.configure(profile, PARAMS, stamp)
        self.assertEqual(macos.unconfigure(selected + installed, PARAMS, stamp), profile)

    def test_loopback(self):
        with cli.session(self.home) as name:
            url = urlsplit(
                tomllib.loads((self.home / (name + ".config.toml")).read_text())["openai_base_url"]
            )
            self.assertEqual(url.hostname, "127.0.0.1")

            def send(path, headers, body=None):
                conn = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
                try:
                    conn.request("POST" if body is not None else "GET", path, body, headers)
                    r = conn.getresponse()
                    return r.status, r.read()
                finally:
                    conn.close()

            self.assertEqual(send(url.path + "/health", {})[0], 204)
            self.assertEqual(send("/health", {})[0], 404)
            self.assertEqual(send(url.path + "/health", {"Origin": "https://example.org"})[0], 404)
            self.assertEqual(send(url.path + "/responses", {}, b"{}")[0], 401)
            with (
                patch.object(router, "env_file", return_value=FILE_VALUES),
                patch("http.client.HTTPSConnection") as upstream,
            ):
                reply = upstream.return_value.getresponse.return_value
                reply.status = 200
                reply.getheaders.return_value = [("Content-Type", "text/event-stream")]
                reply.read1.side_effect = [b"data: ready\n\n", b""]
                content = zstd.compress(b'{"model":"deepseek-flash","input":"hello"}')
                self.assertEqual(
                    send(
                        url.path + "/responses", dict(AUTH, **{"Content-Encoding": "zstd"}), content
                    ),
                    (200, b"data: ready\n\n"),
                )
                self.assertEqual(upstream.call_args.args[0], "api.deepseek.com")
                _, path, body, headers = upstream.return_value.request.call_args.args
                self.assertEqual(path, "/responses")
                self.assertEqual(
                    headers["Authorization"], "Bearer " + FILE_VALUES["DEEPSEEK_API_KEY"]
                )
                self.assertNotIn("Cookie", headers)
                self.assertEqual(json.loads(body)["input"], "hello")


class Routing(unittest.TestCase):
    def test_credentials(self):
        for model in catalog.DEEPSEEK:
            data = {
                "model": model,
                "input": [
                    {
                        "type": "message",
                        "content": "hello",
                        "internal_chat_message_metadata_passthrough": "private",
                    },
                    {"type": "reasoning", "encrypted_content": "private"},
                ],
                "metadata": "private",
            }
            with patch.object(router, "env_file", return_value=FILE_VALUES):
                host, path, raw, headers = router.route(
                    "/responses", model, AUTH, b"", data, "route-prefix"
                )
            self.assertEqual((host, path), ("api.deepseek.com", "/responses"))
            self.assertNotIn(b"private", raw)
            self.assertEqual(set(headers), {"Authorization", "Content-Type", "Accept"})
            self.assertNotIn("openai", headers["Authorization"])

    def test_guards(self):
        for value in (
            "test-secret-with-quotes'\"",
            "example-provider-secret",
            "example-openai-secret",
            "example-route",
        ):
            with (
                patch.object(
                    router,
                    "env_file",
                    return_value={**FILE_VALUES, "OTHER": "test-secret-with-quotes'\""},
                ),
                self.assertRaisesRegex(ValueError, "protected"),
            ):
                router.route(
                    "/responses", "deepseek-flash", AUTH, b"", {"input": value}, PARAMS["prefix"]
                )
        with self.assertRaises(ValueError):
            router.deepseek_request({"input": "hello"}, {})
        with self.assertRaises(ValueError):
            router.route("/responses", "deepseek-unknown", AUTH, b"", {}, "")

    def test_switch_back(self):
        data = {
            "input": [{"type": "reasoning", "content": [{}]}, {"type": "message", "content": "ok"}]
        }
        with patch.object(router, "env_file", side_effect=AssertionError):
            host, path, raw, out = router.route(
                "/responses", "gpt-test", {**AUTH, "Content-Encoding": "zstd"}, b"", data, "prefix"
            )
        self.assertEqual(host, "chatgpt.com")
        self.assertEqual(path, "/backend-api/codex/responses")
        self.assertNotIn("Content-Encoding", out)
        self.assertEqual(out["Authorization"], AUTH["Authorization"])
        self.assertEqual(json.loads(raw)["input"], [{"type": "message", "content": "ok"}])

    def test_plan(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {**FILE_VALUES, "DUO_ENV_FILE": str(Path(temp) / "env")}))
        plan = "ALIBABA_TOKEN_PLAN_API_KEY"
        os.environ[plan] = "example-alibaba-secret"
        self.assertNotIn(plan, cli.child_env())
        slugs = [
            "qwen-" + s
            for s in (
                "4-max",
                "3.8-max",
                "3.8-flash",
                "3.7-max",
                "3.7-plus",
                "3.6-flash",
                "deepseek-flash",
                "deepseek-v4-pro",
            )
        ]

        def picker():
            return [m["slug"] for m in catalog.combined(MODELS)["models"]]

        models = {m["slug"]: m for m in catalog.combined(MODELS)["models"]}
        self.assertEqual(list(models), ["gpt-test", *catalog.DEEPSEEK, *slugs])
        self.assertEqual(
            {s: m["auto_compact_token_limit"] for s, m in models.items() if m.get("auto_compact_token_limit")},
            {"qwen-deepseek-flash": 700_000, "qwen-deepseek-v4-pro": 700_000},
        )
        for slug in slugs:
            model = models[slug]
            usable = model["context_window"] * model["effective_context_window_percent"] // 100
            self.assertEqual(usable, 900_000, slug)
            self.assertLessEqual(model["context_window"], model["max_context_window"], slug)
            data = {
                "model": slug,
                "input": "ok",
                "tools": [{"type": "web_search"}, {"type": "function"}],
            }
            host, path, raw, headers = router.route("/responses", slug, AUTH, b"", data, "prefix")
            self.assertEqual(
                (host, path),
                ("token-plan.ap-southeast-1.maas.aliyuncs.com", "/compatible-mode/v1/responses"),
            )
            self.assertEqual(headers["Authorization"], "Bearer " + os.environ[plan])
            self.assertEqual(json.loads(raw)["tools"], [{"type": "function"}])
            self.assertEqual(
                json.loads(raw)["model"],
                {
                    "qwen-deepseek-flash": "deepseek-v4.1-flash-1214",
                    "qwen-deepseek-v4-pro": "deepseek-v4-pro-0813",
                }.get(slug, slug.replace("qwen-", "qwen")),
            )
            with self.assertRaises(ValueError):
                router.route("/alpha/search", slug, AUTH, b"", data, "prefix")
        os.environ["DEEPSEEK_API_KEY"] = ""
        self.assertEqual(picker(), ["gpt-test", *slugs])
        with self.assertRaisesRegex(ValueError, "DEEPSEEK_API_KEY"):
            router.route(
                "/responses", "deepseek-flash", AUTH, b"", {"model": "deepseek-flash"}, "prefix"
            )
        os.environ[plan] = ""
        self.assertEqual(picker(), ["gpt-test"])
        with self.assertRaisesRegex(ValueError, plan):
            router.route("/responses", slug, AUTH, b"", data, "prefix")

    def test_web_search(self):
        with patch.object(router, "env_file", return_value=FILE_VALUES):
            host, path, raw, _ = router.route(
                "/alpha/search",
                "deepseek-flash",
                AUTH,
                b"",
                {"commands": ["test"], "id": "private"},
                "prefix",
            )
        self.assertEqual((host, path), ("api.deepseek.com", "/alpha/search"))
        self.assertEqual(json.loads(raw), {"commands": ["test"]})
