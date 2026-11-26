#!/usr/bin/env python3
"""Webhook receiver for the WhatsApp Cloud API. Standard library only.

Meta pushes incoming messages and delivery statuses here. Each one is
appended as a JSON line to WHATSAPP_INBOX, which the MCP server's
list_incoming_messages tool reads.

Environment:
  WHATSAPP_VERIFY_TOKEN   any string; type the same one in the Meta dashboard
  WHATSAPP_APP_SECRET     app secret, used to check X-Hub-Signature-256
  WHATSAPP_INBOX          output file, default ./inbox.jsonl
  PORT                    default 8080

Meta needs a public HTTPS URL; put this behind Caddy/nginx or a tunnel.
"""

import hashlib
import hmac
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

INBOX_LOCK = threading.Lock()


def valid_signature(secret, body, header):
    if not secret:
        return True  # signature check disabled; README warns against this
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):])


def flatten(payload):
    """Turn one webhook payload into flat inbox rows."""
    rows = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                kind = m.get("type")
                part = m.get(kind) if isinstance(m.get(kind), dict) else {}
                text = (part.get("body") or part.get("caption")
                        or (part.get("button_reply") or {}).get("title")
                        or (part.get("list_reply") or {}).get("title")
                        or part.get("text") or part.get("emoji"))
                rows.append({"kind": "message", "id": m.get("id"), "from": m.get("from"),
                             "name": names.get(m.get("from")), "timestamp": m.get("timestamp"),
                             "type": kind, "text": text, "media_id": part.get("id"),
                             "reply_to": (m.get("context") or {}).get("id")})
            for s in value.get("statuses", []):
                rows.append({"kind": "status", "id": s.get("id"), "to": s.get("recipient_id"),
                             "status": s.get("status"), "timestamp": s.get("timestamp"),
                             "errors": [e.get("title") or e.get("message") for e in s.get("errors", [])] or None})
    return rows


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        token = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
        if (q.get("hub.mode", [""])[0] == "subscribe" and token
                and hmac.compare_digest(q.get("hub.verify_token", [""])[0], token)):
            self._reply(200, q.get("hub.challenge", [""])[0])
        else:
            self._reply(403, "forbidden")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not valid_signature(os.environ.get("WHATSAPP_APP_SECRET", ""), body,
                               self.headers.get("X-Hub-Signature-256")):
            self._reply(401, "bad signature")
            return
        try:
            rows = flatten(json.loads(body))
        except ValueError:
            self._reply(400, "bad json")
            return
        with INBOX_LOCK, open(os.environ.get("WHATSAPP_INBOX", "inbox.jsonl"), "a", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._reply(200, "ok")  # Meta retries anything that isn't 200

    def _reply(self, code, text):
        data = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        sys.stderr.write("webhook: " + fmt % args + "\n")


if __name__ == "__main__":
    if not os.environ.get("WHATSAPP_APP_SECRET"):
        sys.stderr.write("warning: WHATSAPP_APP_SECRET not set, signatures are not checked\n")
    port = int(os.environ.get("PORT", "8080"))
    sys.stderr.write(f"webhook listening on :{port}\n")
    ThreadingHTTPServer(("", port), Handler).serve_forever()
