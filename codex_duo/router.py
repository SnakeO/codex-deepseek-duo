"""Loopback-only Responses gateway. No prompts, headers or credentials are logged."""

import gzip
import http.client
import http.server
import io
import json
import secrets

from compression import zstd

from . import providers, history, compaction
from .keys import values as env_file

HOP = set(
    "host connection transfer-encoding content-length keep-alive te trailer proxy-authorization proxy-authenticate upgrade proxy-connection".split()
)
LIMIT = 128 * 1024 * 1024


def deepseek_request(data, values, blocked=(), search=False):
    # No cookies, ChatGPT auth, client metadata, routing headers or account IDs.
    key = providers.credential(data.get("model"), values)
    body = {
        k: v
        for k, v in data.items()
        if k
        in (
            "model",
            "instructions",
            "input",
            "stream",
            "temperature",
            "top_p",
            "max_output_tokens",
            "tools",
            "tool_choice",
            "reasoning",
            "text",
            "safety_check",
        )
    }
    if search:
        body = {
            k: v
            for k, v in data.items()
            if k in ("model", "input", "commands", "settings", "reasoning", "max_output_tokens")
        }
    if isinstance(body.get("input"), list):
        # Keep messages and tool history. Private, provider-specific records
        # cannot be replayed at the other service.
        kinds = {
            "message",
            "function_call",
            "function_call_output",
            "custom_tool_call",
            "custom_tool_call_output",
            "web_search_call",
            "tool_search_call",
            "tool_search_output",
        }
        body["input"] = [
            {
                k: val
                for k, val in v.items()
                if k
                not in (
                    "internal_chat_message_metadata_passthrough",
                    "encrypted_content",
                    "metadata",
                )
            }
            for v in body["input"]
            if v.get("type", "message") in kinds
        ]
    if body.get("tools"):
        allowed = {
            "function",
            "custom",
            "tool_search" if body["model"] == "deepseek-flash" else "web_search",
        }
        body["tools"] = [
            t
            for t in body["tools"]
            if t.get("type") in allowed
            and (t.get("type") != "custom" or t.get("name") == "apply_patch")
        ]
    providers.prepare(body)
    if isinstance(body.get("input"), list):
        body["input"] = history.normalize_tool_history(body["input"])
    history.ensure_continuation_turn(body)
    guards = (
        [v for v in values.values() if len(v) >= 12 and not v.startswith(("http://", "https://"))]
        + list(blocked)
        + [key]
    )
    if compaction.KEY.is_file():
        guards.append(compaction.KEY.read_text().strip())
    return history.encode_body(body, guards), {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if body.get("stream") else "application/json",
    }


def route(path, model, headers, raw, data, prefix):
    items = data.get("input")
    if isinstance(items, list):
        restored = [compaction.restore(i) for i in items]
        if restored != items:
            data = dict(data, input=restored)
    if model in providers.MODELS:
        host, target = providers.endpoint(model, path)
        if path == "/responses" and compaction.triggered(data):
            compaction.cipher()
            data = compaction.summary_request(data)
        token = next(
            (v for k, v in headers.items() if k.lower() == "authorization"), ""
        ).removeprefix("Bearer ")
        raw, out = deepseek_request(
            data, env_file(), (prefix, token), search=path == "/alpha/search"
        )
        return host, target, raw, out
    if not model.startswith(("gpt-", "codex-", "o1", "o3", "o4")):
        raise ValueError("Unknown model. Choose a model from /model.")
    out = {k: v for k, v in headers.items() if k.lower() not in HOP}
    # DeepSeek's Responses API may emit nonportable reasoning content.
    # Preserve ordinary messages, tool output and OpenAI's own opaque records.
    if isinstance(items, list):
        clean = [
            v for v in data["input"] if not (v.get("type") == "reasoning" and v.get("content"))
        ]
        if clean != items:
            data["input"] = clean
            raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
            out = {k: v for k, v in out.items() if k.lower() != "content-encoding"}
    return "chatgpt.com", "/backend-api/codex" + path, raw, out


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.connection.settimeout(60)

    def log_message(self, *a):
        pass

    def error(self, code, message):
        raw = json.dumps({"error": {"message": message, "type": "router_error"}}).encode()
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def valid(self):
        return (
            self.headers.get("Host") == "127.0.0.1:" + str(self.server.server_port)
            and "Origin" not in self.headers
            and self.path.startswith("/" + self.server.prefix + "/")
        )

    def do_GET(self):
        if not self.valid():
            return self.error(404, "No such endpoint")
        if self.path == "/" + self.server.prefix + "/health":
            self.send_response(204)
            self.end_headers()
            return
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self.error(426, "Use HTTP streaming for model routing")
        return self.error(404, "Not supported")

    def do_POST(self):
        if not self.valid():
            return self.error(404, "No such endpoint")
        path = self.path.split("?", 1)[0][len(self.server.prefix) + 1 :]
        if path not in (
            "/responses",
            "/alpha/search",
            "/responses/compact",
            "/responses/compact_v2",
            "/responses/compact_v1",
        ):
            return self.error(404, "Unsupported inference endpoint")
        if not self.headers.get("Authorization", "").startswith("Bearer "):
            return self.error(401, "Please sign in to Codex")
        if (
            self.headers.get("Transfer-Encoding")
            or not self.headers.get("Content-Length", "").isdigit()
        ):
            return self.error(411, "Content-Length required")
        n = int(self.headers["Content-Length"])
        if n > LIMIT:
            return self.error(413, "Input too large")
        self.connection.settimeout(120)
        raw = self.rfile.read(n)
        enc = self.headers.get("Content-Encoding", "identity").lower()
        try:
            if enc == "zstd":
                plain = zstd.ZstdFile(io.BytesIO(raw)).read(LIMIT + 1)
            elif enc == "gzip":
                plain = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(LIMIT + 1)
            elif enc == "identity":
                plain = raw
            else:
                return self.error(415, "Unknown content encoding")
            if len(plain) > LIMIT:
                return self.error(413, "Input too large")
            data = json.loads(plain)
            model = data["model"]
            if not isinstance(model, str):
                raise KeyError()
        except Exception:
            return self.error(400, "Unable to decode Responses request")
        try:
            host, target, body, headers = route(
                path, model, self.headers, raw, data, self.server.prefix
            )
        except OSError:
            return self.error(503, "Local DeepSeek configuration unavailable")
        except (UnicodeError, AttributeError, TypeError, KeyError):
            return self.error(400, "Invalid text encoding")
        except ValueError as e:
            return self.error(400, str(e))
        conn = http.client.HTTPSConnection(host, timeout=600)
        started = False
        try:
            conn.request("POST", target, body, headers)
            resp = conn.getresponse()
            if (
                model in providers.MODELS
                and path == "/responses"
                and compaction.triggered(data)
                and resp.status == 200
            ):
                try:
                    payload = compaction.events(resp.read(4 * 1024 * 1024 + 1))
                except (ValueError, KeyError, TypeError, AttributeError):
                    return self.error(502, "Incomplete summary. Retry compaction.")
                started = True
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response_only(resp.status)
            started = True
            for k, v in resp.getheaders():
                if k.lower() not in HOP | {"set-cookie", "location"}:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            while chunk := resp.read1(65536):
                self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
            if not started:
                self.error(502, "Unable to reach " + host)
        finally:
            conn.close()


class Server(http.server.ThreadingHTTPServer):
    def handle_error(self, *args):
        pass

    def __init__(self, *, listener=None, prefix=None):
        self.prefix = prefix or secrets.token_hex(32)
        if listener is None:
            super().__init__(("127.0.0.1", 0), Handler)
        else:
            addr = listener.getsockname()
            if addr[0] != "127.0.0.1":
                raise ValueError("Listener must be loopback only")
            super().__init__(addr, Handler, bind_and_activate=False)
            self.socket.close()
            self.socket = listener
            self.server_port = addr[1]

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server_port}/{self.prefix}"
