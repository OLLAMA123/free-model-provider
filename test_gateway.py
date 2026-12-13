import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import gateway


class FreeProviderTest(unittest.TestCase):
    def test_kilo_catalog_excludes_paid_auto_and_non_text_routes(self):
        free = {
            "id": "vendor/free:free",
            "isFree": True,
            "architecture": {"output_modalities": ["text"]},
            "pricing": {"prompt": "0", "completion": "0"},
        }
        catalog = [free, {**free, "id": "kilo-auto/free"},
                   {**free, "id": "openrouter/free"},
                   {**free, "id": "vendor/auto", "autoRouting": {"routes": []}},
                   {**free, "id": "vendor/paid", "pricing": {"prompt": "0.1", "completion": "0"}},
                   {**free, "id": "vendor/image", "architecture": {"output_modalities": ["image"]}}]
        response = io.BytesIO(json.dumps({"data": catalog}).encode())
        response.status = 200
        with patch.object(gateway, "open_kilo", return_value=(io.BytesIO(), response)):
            self.assertEqual(list(gateway.kilo_catalog()), ["kilo/vendor/free:free"])

    def test_opencode_waits_for_bridge_after_server_responds(self):
        with tempfile.TemporaryDirectory() as directory, gateway.OpenCode(Path(directory)) as adapter:
            adapter.binary = "opencode"

            def launch(_, **kwargs):
                kwargs["stdout"].write(b"server listening on http://127.0.0.1:12345\n")
                kwargs["stdout"].flush()
                return process

            def publish_port(_):
                (adapter.root / "bridge-port").write_text("23456")

            with patch.object(gateway.subprocess, "Popen", side_effect=launch) as start, patch.object(
                gateway.time, "sleep", side_effect=publish_port
            ), patch.object(adapter, "request", side_effect=[
                (200, {"data": []}), (200, [{"id": "big-pickle", "name": "Big Pickle"}]),
            ]) as request:
                process = start.return_value
                process.poll.return_value = None
                self.assertEqual(list(adapter.catalog()), ["opencode/big-pickle"])
                self.assertEqual(
                    [call.args for call in request.call_args_list],
                    [(12345, "/api/model"), (23456, "/models")],
                )

    def test_opencode_reuses_text_api_and_maps_quota(self):
        with tempfile.TemporaryDirectory() as root, gateway.OpenCode(Path(root)) as adapter:
            adapter.port = 12345
            model = "opencode/big-pickle"
            catalogue = [{"id": "big-pickle", "name": "Big Pickle"}]
            completion = {"text": "OK", "tokens": {"input": 2, "output": 1}}
            quota = {"message": "Free usage limit reached.", "code": "provider.free-limit",
                     "retryAfterMs": 2000}
            body = {"messages": [{"role": "user", "content": "Test"}]}
            with patch.object(adapter, "start"), patch.object(
                adapter, "request", side_effect=[(200, catalogue), (200, completion), (429, quota)]
            ) as api:
                self.assertEqual(list(adapter.catalog()), [model])
                self.assertEqual(adapter.chat(model, body), (
                    "OK", {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}
                ))
                self.assertEqual(api.call_args.args[:2], (12345, "/generate"))
                self.assertEqual(api.call_args.args[2]["id"], "big-pickle")
                with self.assertRaises(gateway.GatewayError) as raised:
                    adapter.chat(model, body)
                self.assertEqual((raised.exception.status, raised.exception.retry_after), (429, 2))
                with self.assertRaises(gateway.GatewayError):
                    adapter.chat(model, body)
                self.assertEqual(api.call_count, 3)

    def test_opencode_restarts_an_exited_child_and_reuses_the_replacement(self):
        with tempfile.TemporaryDirectory() as directory, gateway.OpenCode(Path(directory)) as adapter:
            adapter.binary = "opencode"
            adapter.process = Mock()
            adapter.process.poll.return_value = 143
            adapter.port = 23456
            port_file = adapter.root / "bridge-port"
            port_file.write_text("23456")
            (adapter.root / "config/opencode").mkdir(parents=True)
            replacement = Mock()
            replacement.poll.return_value = None

            def launch(_, **kwargs):
                self.assertFalse(port_file.exists())
                kwargs["stdout"].write(b"server listening on http://127.0.0.1:12345\n")
                kwargs["stdout"].flush()
                return replacement

            def request(port, path, *_args, **_kwargs):
                if path == "/api/model":
                    self.assertEqual(port, 12345)
                    port_file.write_text("34567")
                    return 200, {"data": []}
                self.assertEqual((port, path), (34567, "/generate"))
                return 200, {"text": "OK"}

            body = {"messages": [{"role": "user", "content": "Test"}]}
            with patch.object(gateway.subprocess, "Popen", side_effect=launch) as spawn, patch.object(
                adapter, "request", side_effect=request
            ) as api:
                for _ in range(2):
                    self.assertEqual(adapter.chat("opencode/big-pickle", body), ("OK", None))
                spawn.assert_called_once()
                self.assertEqual(api.call_count, 3)

    def test_opencode_disconnect_stops_child_without_replaying_generation(self):
        with tempfile.TemporaryDirectory() as directory, gateway.OpenCode(Path(directory)) as adapter:
            adapter.binary = "opencode"
            process = adapter.process = Mock()
            process.poll.return_value = None
            adapter.port = 23456
            body = {"messages": [{"role": "user", "content": "Test"}]}
            with patch.object(adapter, "request", side_effect=ConnectionRefusedError) as api:
                with self.assertRaises(gateway.GatewayError) as raised:
                    adapter.chat("opencode/big-pickle", body)
                self.assertEqual((raised.exception.status, raised.exception.code), (503, "opencode_unavailable"))
                api.assert_called_once()
            process.terminate.assert_called_once()
            self.assertIsNone(adapter.port)

    def test_opencode_rejects_tools_before_calling_runtime(self):
        with tempfile.TemporaryDirectory() as root, gateway.OpenCode(Path(root)) as adapter:
            with patch.object(adapter, "request") as api:
                with self.assertRaises(gateway.GatewayError) as raised:
                    adapter.chat("opencode/big-pickle", {
                        "messages": [{"role": "user", "content": "Test"}],
                        "tools": [{"type": "function", "function": {"name": "read_file"}}],
                    })
                self.assertEqual(raised.exception.status, 400)
                api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
