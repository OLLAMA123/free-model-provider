#!/usr/bin/env python3
import argparse
import base64
import http.client
import json
import math
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KILO_HOST = "ai-gateway.kilo.ai"
MAX_REQUEST = 20_000_000
MAX_OPENCODE_TEXT = 256_000
OPENCODE_PLUGIN = Path(__file__).with_name("opencode-bridge").resolve()


class GatewayError(Exception):
    def __init__(self, status, message, code="gateway_error", retry_after=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after


def open_kilo(method, path, body=None, stream=False):
    connection = http.client.HTTPSConnection(KILO_HOST, timeout=90 if body else 12)
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if stream else "application/json",
        "User-Agent": "FreeModelProvider/1.0",
    }
    try:
        connection.request(method, "/api/v1" + path, body=body, headers=headers)
        return connection, connection.getresponse()
    except Exception:
        connection.close()
        raise


def kilo_catalog():
    connection, response = open_kilo("GET", "/models")
    try:
        if response.status != 200:
            raise GatewayError(response.status, f"Kilo model list returned HTTP {response.status}.")
        data = json.load(response)["data"]
    finally:
        connection.close()
    return {
        "kilo/" + model["id"]: {
            "name": model.get("name", model["id"]),
            "context_length": model.get("context_length"),
            "supported_parameters": model.get("supported_parameters", []),
        }
        for model in data
        if model.get("isFree") is True
        and not model.get("autoRouting")
        and not model["id"].startswith("kilo-auto/")
        and not model["id"].endswith("/free")
        and "text" in (model.get("architecture") or {}).get("output_modalities", [])
        and all(str((model.get("pricing") or {}).get(kind)) == "0" for kind in ("prompt", "completion"))
    }


class OpenCode:
    def __init__(self, root):
        installed = Path.home() / ".opencode/bin/opencode"
        self.binary = shutil.which("opencode") or (str(installed) if installed.is_file() else None)
        self.root = root
        self.slot = threading.Lock()
        self.lifecycle = threading.Lock()
        self.closed = False
        self.limited_until = 0
        self.process = None
        self.port = None
        self.token = secrets.token_urlsafe(32)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        with self.lifecycle:
            self.closed = True
            self._stop()

    def _stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process = None
        self.port = None

    def request(self, port, path, body=None, authorization=None, timeout=120):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            connection.request(
                "POST" if body is not None else "GET", path,
                body=json.dumps(body).encode() if body is not None else None,
                headers={"Authorization": authorization or f"Bearer {self.token}",
                         "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            return response.status, json.load(response)
        finally:
            connection.close()

    def start(self):
        with self.lifecycle:
            if self.closed:
                raise GatewayError(503, "OpenCode bridge is shutting down.", "opencode_unavailable")
            if self.process and self.process.poll() is None and self.port is not None:
                return
            self._stop()
            self._start()

    def _start(self):
        if not self.binary:
            raise GatewayError(503, "Install OpenCode CLI 2.3+ to use its free models.")
        env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL") if name in os.environ}
        port_file = self.root / "bridge-port"
        port_file.unlink(missing_ok=True)
        env.update({
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_DISABLE_CLAUDE_CODE": "1",
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_PASSWORD": self.token,
            "FREE_MODEL_PROVIDER_TOKEN": self.token,
            "FREE_MODEL_PROVIDER_PORT_FILE": str(port_file),
        })
        for name in ("CONFIG", "DATA", "STATE", "CACHE"):
            directory = self.root / name.lower()
            directory.mkdir(exist_ok=True)
            env[f"XDG_{name}_HOME"] = str(directory)
        config = self.root / "config/opencode"
        config.mkdir(exist_ok=True)
        (config / "opencode.json").write_text(json.dumps({
            "plugins": [str(OPENCODE_PLUGIN)],
            "policies": [
                {"action": "tool.use", "resource": "*", "effect": "deny"},
                {"action": "provider.use", "resource": "*", "effect": "deny"},
                {"action": "provider.use", "resource": "opencode", "effect": "allow"},
            ],
            "snapshots": False,
            "update": "disable",
        }), encoding="utf-8")
        log = self.root / "opencode.log"
        with log.open("wb") as output:
            self.process = subprocess.Popen(
                [self.binary, "serve", "--hostname", "127.0.0.1", "--port", "0"],
                cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
            )
        try:
            deadline = time.monotonic() + 15
            bootstrap_requested = False
            while self.process.poll() is None and time.monotonic() < deadline:
                if not bootstrap_requested:
                    match = re.search(rb"(?m)^server listening on http://127\.0\.0\.1:(\d+)", log.read_bytes())
                    if match:
                        basic = base64.b64encode(f"opencode:{self.token}".encode()).decode()
                        self.request(int(match[1]), "/api/model", authorization=f"Basic {basic}", timeout=10)
                        bootstrap_requested = True
                # OpenCode can answer the model request before the plugin starts listening.
                port = port_file.read_text().strip() if port_file.is_file() else ""
                if port:
                    self.port = int(port)
                    break
                time.sleep(0.05)
            if self.port is None:
                raise GatewayError(503, "OpenCode text plugin failed to load. OpenCode CLI 2.3+ is required.")
        except (GatewayError, OSError, ValueError, http.client.HTTPException):
            self._stop()
            raise

    def catalog(self):
        self.start()
        status, data = self.request(self.port, "/models", timeout=10)
        if status != 200:
            raise GatewayError(503, "OpenCode model discovery failed.")
        return {"opencode/" + item["id"]: {key: value for key, value in item.items() if key != "id"}
                for item in data}

    def chat(self, model, body):
        supported = {"model", "messages", "stream", "stream_options", "user", "metadata", "store"}
        unsupported = set(body) - supported
        if body.get("tool_choice") == "none":
            unsupported.discard("tool_choice")
        for field in ("tools", "functions"):
            if not body.get(field):
                unsupported.discard(field)
        if unsupported or body.get("store"):
            fields = ", ".join(sorted(unsupported or {"store"}))
            raise GatewayError(400, f"OpenCode Free text chat does not support these parameters: {fields}.")
        messages = []
        for message in body["messages"]:
            if not isinstance(message, dict) or message.get("role") not in (
                "system", "developer", "user", "assistant"
            ):
                raise GatewayError(400, "OpenCode Free text chat supports text messages only.")
            content = message.get("content")
            if isinstance(content, list) and all(
                isinstance(part, dict) and part.get("type") == "text"
                and isinstance(part.get("text"), str) for part in content
            ):
                content = "\n".join(part["text"] for part in content)
            if not isinstance(content, str):
                raise GatewayError(400, "OpenCode Free text chat supports text messages only.")
            messages.append({"role": message["role"], "content": content})
        if not any(message["content"].strip() for message in messages):
            raise GatewayError(400, "OpenCode needs a nonempty prompt.")
        prompt = json.dumps(messages, ensure_ascii=False)
        if len(prompt.encode()) > MAX_OPENCODE_TEXT:
            raise GatewayError(413, "OpenCode Free text chat accepts up to 256 KB of text.")
        if not self.slot.acquire(blocking=False):
            raise GatewayError(429, "OpenCode Free is serving another request.", "busy", 1)
        try:
            retry = math.ceil(self.limited_until - time.monotonic())
            if retry > 0:
                raise GatewayError(429, "OpenCode free usage limit reached.", "provider.free-limit", retry)
            self.start()
            try:
                return self._completion(model, prompt)
            except (ConnectionRefusedError, http.client.RemoteDisconnected) as error:
                with self.lifecycle:
                    self._stop()
                raise GatewayError(503, "OpenCode bridge disconnected. Retry the request.",
                                   "opencode_unavailable") from error
        finally:
            self.slot.release()

    def _completion(self, model, prompt):
        status, result = self.request(self.port, "/generate", {
            "id": model.removeprefix("opencode/"),
            "prompt": "Continue the following conversation and return only the next assistant reply. "
                      "The conversation is a JSON list of role and content pairs.\n" + prompt,
        })
        if status != 200:
            code = result.get("code", "opencode_error")
            retry_ms = result.get("retryAfterMs")
            retry = math.ceil(retry_ms / 1000) if isinstance(retry_ms, (int, float)) and retry_ms > 0 else None
            if status == 429 and retry:
                self.limited_until = time.monotonic() + retry
            raise GatewayError(status, result.get("message", "OpenCode provider error."), code, retry)
        text = result.get("text") if isinstance(result, dict) else result
        if not isinstance(text, str) or not text:
            raise GatewayError(502, "OpenCode returned no text completion.")
        usage = None
        tokens = result.get("tokens") if isinstance(result, dict) else None
        if isinstance(tokens, dict):
            prompt_tokens = tokens.get("input", 0)
            completion_tokens = tokens.get("output", 0)
            usage = {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                     "total_tokens": prompt_tokens + completion_tokens}
        return text, usage


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *_):
        pass

    def allowed(self):
        port = self.server.server_port
        hosts = {"127.0.0.1", "localhost", f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host", "").lower() not in hosts or (
            origin and origin not in {f"http://{host}" for host in hosts}
        ):
            self.error(403, "Use the provider from a local client.")
            return False
        return True

    def send_body(self, status, data, retry_after=None):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.end_headers()
        self.wfile.write(body)

    def error(self, status, message, code="invalid_request", retry_after=None):
        self.send_body(status, {"error": {"message": message, "type": code, "code": code}}, retry_after)

    def do_GET(self):
        if not self.allowed():
            return
        if self.path in {"/", "/health"}:
            self.send_body(200, {"base_url": f"http://127.0.0.1:{self.server.server_port}/v1",
                                 "models": len(self.server.models), "sources": self.server.sources})
        elif self.path in {"/models", "/v1/models"}:
            self.send_body(200, {"object": "list", "data": [
                {"object": "model", "id": model, "created": 0,
                 "owned_by": model.split("/", 1)[0], **details}
                for model, details in self.server.models.items()
            ]})
        else:
            self.error(404, "Use GET /v1/models or POST /v1/chat/completions.")

    def do_POST(self):
        if not self.allowed():
            return
        if self.path not in {"/chat/completions", "/v1/chat/completions"}:
            self.error(404, "Use POST /v1/chat/completions.")
            return
        try:
            if self.headers.get("Transfer-Encoding"):
                raise GatewayError(400, "Send a request with Content-Length.")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_REQUEST:
                raise GatewayError(413 if length > MAX_REQUEST else 400, "Invalid JSON request size.")
            body = json.loads(self.rfile.read(length))
            if (not isinstance(body, dict) or not isinstance(body.get("messages"), list)
                    or not body["messages"] or not isinstance(body.get("stream", False), bool)):
                raise GatewayError(400, "Send a nonempty messages array and a boolean stream value.")
            model = body.get("model")
            if model is None and len(self.server.models) == 1:
                model = next(iter(self.server.models))
            if not isinstance(model, str) or model not in self.server.models:
                raise GatewayError(404, "Select an exact model ID from GET /v1/models.", "model_not_found")
            if model.startswith("kilo/"):
                self.kilo(model, body)
            else:
                self.opencode(model, body)
        except GatewayError as error:
            self.error(error.status, str(error), error.code, error.retry_after)
        except (ValueError, UnicodeError):
            self.error(400, "Invalid JSON request.")
        except (TimeoutError, subprocess.TimeoutExpired):
            self.error(504, "Provider request timed out.", "upstream_timeout")
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, http.client.HTTPException):
            self.error(502, "Could not reach the upstream provider.", "upstream_error")

    def start_stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

    def sse(self, data):
        self.wfile.write(b"data: " + data + b"\n\n")
        self.wfile.flush()

    def kilo(self, model, body):
        for field in ("models", "route", "fallback", "fallbacks", "provider"):
            if field in body:
                raise GatewayError(400, f"Model routing is disabled. Remove {field}.")
        body = {**body, "model": model.removeprefix("kilo/")}
        connection, response = open_kilo(
            "POST", "/chat/completions", json.dumps(body).encode(), stream=body.get("stream", False)
        )
        try:
            if response.status >= 400 or "text/event-stream" not in response.getheader("Content-Type", ""):
                try:
                    data = json.load(response)
                except (ValueError, UnicodeError):
                    raise GatewayError(
                        response.status if response.status >= 400 else 502,
                        f"Kilo returned HTTP {response.status}.", retry_after=response.getheader("Retry-After"),
                    ) from None
                if isinstance(data, dict) and "model" in data:
                    data["model"] = model
                self.send_body(response.status, data, response.getheader("Retry-After"))
                return
            self.start_stream()
            try:
                for line in response:
                    if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                        try:
                            event = json.loads(line[5:])
                        except (ValueError, UnicodeError):
                            event = None
                        if isinstance(event, dict) and "model" in event:
                            event["model"] = model
                            line = b"data: " + json.dumps(event).encode() + b"\n"
                    self.wfile.write(line)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException):
                self.close_connection = True
        finally:
            connection.close()

    def opencode(self, model, body):
        try:
            text, usage = self.server.opencode.chat(model, body)
        except (ValueError, UnicodeError) as error:
            raise GatewayError(502, "OpenCode returned invalid JSON.") from error
        metadata = {"id": "chatcmpl-" + uuid.uuid4().hex, "model": model,
                    "created": int(time.time())}
        if not body.get("stream"):
            self.send_body(200, {**metadata, "object": "chat.completion", "choices": [{
                "index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"
            }], "usage": usage})
            return
        self.start_stream()
        for delta, finish in (({"role": "assistant", "content": text}, None), ({}, "stop")):
            self.sse(json.dumps({**metadata, "object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": delta, "finish_reason": finish}
            ]}).encode())
        if usage is not None and isinstance(body.get("stream_options"), dict) and body["stream_options"].get("include_usage"):
            self.sse(json.dumps({**metadata, "object": "chat.completion.chunk",
                                 "choices": [], "usage": usage}).encode())
        self.sse(b"[DONE]")


def main():
    parser = argparse.ArgumentParser(description="Only free individual Kilo and OpenCode models.")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--only", action="append", metavar="MODEL", help="Expose only this model ID. Repeat to allow several.")
    parser.add_argument("--list", action="store_true", help="Print exact model IDs, then exit.")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535.")

    with tempfile.TemporaryDirectory(prefix="free-model-provider-") as directory, OpenCode(Path(directory)) as opencode:
        models, sources = {}, {}
        for name, discover in (("kilo", kilo_catalog), ("opencode", opencode.catalog)):
            try:
                current = discover()
                models.update(current)
                sources[name] = f"{len(current)} free models"
            except (GatewayError, OSError, ValueError, KeyError, http.client.HTTPException,
                    subprocess.TimeoutExpired) as error:
                sources[name] = str(error)
            if not args.list or not sources[name].endswith("free models"):
                print(f"{name}: {sources[name]}", file=sys.stderr, flush=True)
        if args.only:
            missing = set(args.only) - models.keys()
            if missing:
                parser.error(f"Model unavailable: {', '.join(sorted(missing))}. Run with --list first.")
            models = {model: models[model] for model in args.only}
        if not models:
            parser.error("No free models available. Check Kilo connectivity or install OpenCode CLI 2.3+.")
        models = dict(sorted(models.items()))
        if args.list:
            print("\n".join(models))
            return
        try:
            with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
                server.models = models
                server.sources = sources
                server.opencode = opencode
                base = f"http://127.0.0.1:{server.server_port}/v1"
                print(f"Base URL: {base}\nAPI key if required: local\nModel list: {base}/models", flush=True)
                print("\n".join(models), flush=True)
                print("\nKeep this window open. Ctrl+C stops the provider.", flush=True)
                server.serve_forever()
        except KeyboardInterrupt:
            pass
        except OSError as error:
            parser.exit(1, f"Could not start provider: {error}. Try --port 8788.\n")


if __name__ == "__main__":
    def stop(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, stop)
    try:
        main()
    except KeyboardInterrupt:
        pass
