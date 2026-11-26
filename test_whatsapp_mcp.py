"""Tests. Run: python3 -m unittest -v"""

import hashlib
import hmac
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import webhook
import whatsapp_mcp as wa

ENV = {"WHATSAPP_TOKEN": "tok", "WHATSAPP_PHONE_NUMBER_ID": "111", "WHATSAPP_BUSINESS_ACCOUNT_ID": "222"}


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_urlopen(response, captured):
    def _open(req, timeout=None):
        captured.append(req)
        return FakeResp(json.dumps(response).encode())
    return _open


def rpc(method, params=None, msg_id=1):
    return wa.handle({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}})


def call(name, args):
    return rpc("tools/call", {"name": name, "arguments": args})["result"]


@mock.patch.dict(os.environ, ENV, clear=True)
class ProtocolTests(unittest.TestCase):
    def test_initialize_echoes_supported_version(self):
        r = rpc("initialize", {"protocolVersion": "2025-03-26"})["result"]
        self.assertEqual(r["protocolVersion"], "2025-03-26")
        self.assertIn("tools", r["capabilities"])

    def test_initialize_unknown_version_falls_back(self):
        r = rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(r["protocolVersion"], wa.PROTOCOL_VERSIONS[0])

    def test_notification_gets_no_response(self):
        self.assertIsNone(wa.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_tools_list_has_schemas(self):
        tools = rpc("tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        self.assertIn("send_text", names)
        self.assertIn("send_template", names)
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")

    def test_unknown_method(self):
        self.assertEqual(rpc("nope")["error"]["code"], -32601)

    def test_serve_loop_handles_bad_json(self):
        out = io.StringIO()
        wa.serve(io.StringIO('not json\n{"jsonrpc":"2.0","id":7,"method":"ping"}\n'), out)
        lines = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertEqual(lines[1], {"jsonrpc": "2.0", "id": 7, "result": {}})


@mock.patch.dict(os.environ, ENV, clear=True)
class SendTests(unittest.TestCase):
    def test_send_text_posts_right_body(self):
        captured = []
        resp = {"messages": [{"id": "wamid.X"}]}
        with mock.patch("urllib.request.urlopen", fake_urlopen(resp, captured)):
            r = call("send_text", {"to": "+39 333 123 4567", "body": "Ciao"})
        self.assertFalse(r["isError"])
        self.assertEqual(r["structuredContent"]["message_id"], "wamid.X")
        req = captured[0]
        self.assertEqual(req.full_url, "https://graph.facebook.com/v23.0/111/messages")
        self.assertEqual(req.get_header("Authorization"), "Bearer tok")
        body = json.loads(req.data)
        self.assertEqual(body["to"], "393331234567")
        self.assertEqual(body["text"]["body"], "Ciao")

    def test_template_with_parameters(self):
        captured = []
        with mock.patch("urllib.request.urlopen", fake_urlopen({"messages": [{"id": "m"}]}, captured)):
            call("send_template", {"to": "393331234567", "name": "order_ready",
                                   "language": "it", "body_parameters": ["Albert", 42]})
        t = json.loads(captured[0].data)["template"]
        self.assertEqual(t["language"]["code"], "it")
        self.assertEqual(t["components"][0]["parameters"][1], {"type": "text", "text": "42"})

    def test_media_needs_one_source(self):
        r = call("send_media", {"to": "393331234567", "type": "image"})
        self.assertTrue(r["isError"])

    def test_dry_run_does_not_call_network(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_DRY_RUN": "1"}), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            r = call("send_text", {"to": "393331234567", "body": "hi"})
        self.assertTrue(r["structuredContent"]["dry_run"])

    def test_allowlist_blocks_other_numbers(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_ALLOWED_RECIPIENTS": "+39 333 000 0000"}), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            r = call("send_text", {"to": "393331234567", "body": "hi"})
        self.assertTrue(r["isError"])
        self.assertIn("ALLOWED_RECIPIENTS", r["content"][0]["text"])

    def test_bad_number(self):
        r = call("send_text", {"to": "12", "body": "hi"})
        self.assertTrue(r["isError"])

    def test_missing_token(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_TOKEN": ""}):
            r = call("send_text", {"to": "393331234567", "body": "hi"})
        self.assertIn("WHATSAPP_TOKEN", r["content"][0]["text"])

    def test_24h_window_error_gets_hint(self):
        err = json.dumps({"error": {"code": 131047, "message": "Re-engagement message",
                                    "error_data": {"details": "Message failed to send"}}}).encode()

        def boom(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 400, "Bad", {}, io.BytesIO(err))

        with mock.patch("urllib.request.urlopen", boom):
            r = call("send_text", {"to": "393331234567", "body": "hi"})
        self.assertTrue(r["isError"])
        self.assertIn("send_template", r["content"][0]["text"])


@mock.patch.dict(os.environ, ENV, clear=True)
class ReadTests(unittest.TestCase):
    def test_list_templates_extracts_body(self):
        resp = {"data": [{"name": "hello_world", "language": "en_US", "status": "APPROVED",
                          "category": "UTILITY", "components": [{"type": "BODY", "text": "Hello {{1}}"}]}]}
        captured = []
        with mock.patch("urllib.request.urlopen", fake_urlopen(resp, captured)):
            r = call("list_templates", {"status": "APPROVED"})
        self.assertIn("222/message_templates", captured[0].full_url)
        self.assertIn("Hello {{1}}", r["content"][0]["text"])

    def test_inbox_filter(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write(json.dumps({"kind": "message", "from": "393331234567", "text": "a"}) + "\n")
            f.write(json.dumps({"kind": "message", "from": "391111111111", "text": "b"}) + "\n")
        try:
            with mock.patch.dict(os.environ, {"WHATSAPP_INBOX": f.name}):
                r = call("list_incoming_messages", {"from": "+39 333 123 4567"})
            self.assertEqual([m["text"] for m in r["structuredContent"]["messages"]], ["a"])
        finally:
            os.unlink(f.name)


class WebhookTests(unittest.TestCase):
    PAYLOAD = {"entry": [{"changes": [{"value": {
        "contacts": [{"wa_id": "393331234567", "profile": {"name": "Maria"}}],
        "messages": [{"from": "393331234567", "id": "wamid.1", "timestamp": "1", "type": "text",
                      "text": {"body": "Siete aperti?"}}],
        "statuses": [{"id": "wamid.0", "recipient_id": "393331234567", "status": "read", "timestamp": "2"}]}}]}]}

    def test_flatten(self):
        rows = webhook.flatten(self.PAYLOAD)
        self.assertEqual(rows[0]["name"], "Maria")
        self.assertEqual(rows[0]["text"], "Siete aperti?")
        self.assertEqual(rows[1]["status"], "read")

    def test_signature(self):
        body = b'{"a":1}'
        sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
        self.assertTrue(webhook.valid_signature("secret", body, sig))
        self.assertFalse(webhook.valid_signature("secret", body, "sha256=00"))
        self.assertFalse(webhook.valid_signature("secret", body, None))


if __name__ == "__main__":
    unittest.main()
