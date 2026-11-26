#!/usr/bin/env python3
"""MCP server for the WhatsApp Cloud API.

One file, Python standard library only. Speaks MCP over stdio
(newline-delimited JSON-RPC 2.0) and calls Meta's Graph API.

Environment:
  WHATSAPP_TOKEN                 access token (system user token recommended)
  WHATSAPP_PHONE_NUMBER_ID       the sending phone number's ID
  WHATSAPP_BUSINESS_ACCOUNT_ID   WABA ID, needed only for list_templates
  WHATSAPP_API_VERSION           Graph API version, default v23.0
  WHATSAPP_ALLOWED_RECIPIENTS    optional comma list; sends to anyone else are refused
  WHATSAPP_DRY_RUN               "1" returns the request instead of sending it
  WHATSAPP_INBOX                 JSONL file written by webhook.py, default ./inbox.jsonl
"""

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

SERVER_NAME = "whatsapp-cloud-api"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
GRAPH = "https://graph.facebook.com"


class ToolError(Exception):
    """An error the model should see and can act on."""


# ---------------------------------------------------------------- config

def env(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        raise ToolError(f"{name} is not set. See the README for setup.")
    return value


def normalize_number(raw):
    """WhatsApp wants digits only, with country code: +39 333 123 4567 -> 393331234567."""
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("00"):
        digits = digits[2:]
    if not 8 <= len(digits) <= 15:
        raise ToolError(f"'{raw}' is not a phone number in international format (e.g. +393331234567).")
    return digits


def check_allowed(to):
    allowed = env("WHATSAPP_ALLOWED_RECIPIENTS", "")
    if not allowed.strip():
        return
    allowed_set = {normalize_number(n) for n in allowed.split(",") if n.strip()}
    if to not in allowed_set:
        raise ToolError(f"{to} is not in WHATSAPP_ALLOWED_RECIPIENTS; message not sent.")


# ---------------------------------------------------------------- graph api

def graph_request(method, path, body=None, query=None):
    token = env("WHATSAPP_TOKEN", required=True)
    version = env("WHATSAPP_API_VERSION", "v23.0")
    url = f"{GRAPH}/{version}/{path}"
    if query:
        url += "?" + urllib.parse.urlencode(query)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        with e:
            raw = e.read()
        raise ToolError(explain_graph_error(e.code, raw)) from None
    except urllib.error.URLError as e:
        raise ToolError(f"Could not reach the Graph API: {e.reason}") from None


# Codes worth a plain-language hint, so an agent knows what to do next.
HINTS = {
    131047: "More than 24 hours since this user last wrote. Free-form messages are closed; use send_template.",
    131026: "The number can't receive this message (not on WhatsApp, old app, or hasn't accepted the terms).",
    131030: "Recipient isn't in the test number's allowed list. Add it in the Meta app dashboard.",
    132001: "Template name or language not found. Run list_templates to see what's approved.",
    132000: "Template parameter count doesn't match the template body.",
    190: "Access token expired or invalid. Generate a new one.",
    100: "Invalid parameter. Check the phone number ID and the request fields.",
    80007: "Rate limit hit for this WhatsApp Business Account. Wait and retry.",
    130429: "Throughput limit hit. Slow down and retry.",
}


def explain_graph_error(status, raw):
    try:
        err = json.loads(raw).get("error", {})
    except (ValueError, AttributeError):
        return f"Graph API HTTP {status}: {raw[:500]!r}"
    code = err.get("code")
    detail = (err.get("error_data") or {}).get("details") or err.get("message", "")
    msg = f"Graph API error {code} (HTTP {status}): {detail}"
    hint = HINTS.get(code)
    if hint:
        msg += f"\nHint: {hint}"
    return msg


def send(to, payload):
    to = normalize_number(to)
    check_allowed(to)
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, **payload}
    phone_id = env("WHATSAPP_PHONE_NUMBER_ID", required=True)
    if env("WHATSAPP_DRY_RUN", "") == "1":
        return {"dry_run": True, "would_post": f"{phone_id}/messages", "body": body}
    result = graph_request("POST", f"{phone_id}/messages", body)
    messages = result.get("messages") or [{}]
    return {"sent": True, "to": to, "message_id": messages[0].get("id"),
            "status": messages[0].get("message_status", "accepted")}


# ---------------------------------------------------------------- tools

def tool_send_text(args):
    text = args.get("body", "")
    if not text.strip():
        raise ToolError("body is empty.")
    if len(text) > 4096:
        raise ToolError("body is longer than WhatsApp's 4096-character limit.")
    payload = {"type": "text", "text": {"body": text, "preview_url": bool(args.get("preview_url", False))}}
    if args.get("reply_to"):
        payload["context"] = {"message_id": args["reply_to"]}
    return send(args.get("to"), payload)


def tool_send_template(args):
    template = {"name": args.get("name"), "language": {"code": args.get("language", "en_US")}}
    params = args.get("body_parameters") or []
    if params:
        template["components"] = [{"type": "body",
                                   "parameters": [{"type": "text", "text": str(p)} for p in params]}]
    if args.get("components"):
        template["components"] = args["components"]
    if not template["name"]:
        raise ToolError("name is required.")
    return send(args.get("to"), {"type": "template", "template": template})


MEDIA_TYPES = ("image", "document", "audio", "video", "sticker")


def tool_send_media(args):
    kind = args.get("type")
    if kind not in MEDIA_TYPES:
        raise ToolError(f"type must be one of {', '.join(MEDIA_TYPES)}.")
    if bool(args.get("link")) == bool(args.get("media_id")):
        raise ToolError("Give exactly one of link or media_id.")
    media = {"link": args["link"]} if args.get("link") else {"id": args["media_id"]}
    if args.get("caption") and kind in ("image", "document", "video"):
        media["caption"] = args["caption"]
    if args.get("filename") and kind == "document":
        media["filename"] = args["filename"]
    return send(args.get("to"), {"type": kind, kind: media})


def tool_send_reaction(args):
    return send(args.get("to"), {"type": "reaction",
                                 "reaction": {"message_id": args.get("message_id"),
                                              "emoji": args.get("emoji", "")}})


def tool_mark_as_read(args):
    phone_id = env("WHATSAPP_PHONE_NUMBER_ID", required=True)
    body = {"messaging_product": "whatsapp", "status": "read", "message_id": args.get("message_id")}
    if env("WHATSAPP_DRY_RUN", "") == "1":
        return {"dry_run": True, "would_post": f"{phone_id}/messages", "body": body}
    return graph_request("POST", f"{phone_id}/messages", body)


def tool_list_templates(args):
    waba = env("WHATSAPP_BUSINESS_ACCOUNT_ID", required=True)
    query = {"fields": "name,language,status,category,components", "limit": int(args.get("limit", 50))}
    if args.get("status"):
        query["status"] = args["status"]
    result = graph_request("GET", f"{waba}/message_templates", query=query)
    return [{"name": t.get("name"), "language": t.get("language"), "status": t.get("status"),
             "category": t.get("category"),
             "body": next((c.get("text") for c in t.get("components", []) if c.get("type") == "BODY"), None)}
            for t in result.get("data", [])]


def tool_get_phone_number(args):
    phone_id = env("WHATSAPP_PHONE_NUMBER_ID", required=True)
    return graph_request("GET", phone_id, query={
        "fields": "display_phone_number,verified_name,quality_rating,messaging_limit_tier,code_verification_status"})


def tool_list_incoming(args):
    """Read messages that webhook.py stored. Newest last."""
    path = env("WHATSAPP_INBOX", "inbox.jsonl")
    limit = int(args.get("limit", 20))
    sender = normalize_number(args["from"]) if args.get("from") else None
    if not os.path.exists(path):
        return {"messages": [], "note": f"No inbox at {path}. Run webhook.py to receive messages."}
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if sender and row.get("from") != sender:
                continue
            rows.append(row)
    return {"messages": rows[-limit:]}


TO = {"type": "string", "description": "Recipient phone number in international format, e.g. +393331234567."}

TOOLS = {
    "send_text": (tool_send_text, {
        "description": "Send a free-form text message. Only works within 24 hours of the user's last "
                       "message to you; outside that window use send_template.",
        "inputSchema": {"type": "object", "required": ["to", "body"], "properties": {
            "to": TO,
            "body": {"type": "string", "description": "Message text, up to 4096 characters. Supports *bold*, _italic_."},
            "preview_url": {"type": "boolean", "description": "Render a preview for the first URL."},
            "reply_to": {"type": "string", "description": "Message ID (wamid...) to quote-reply to."}}}}),
    "send_template": (tool_send_template, {
        "description": "Send an approved message template. Required to start a conversation or write "
                       "after the 24-hour window. Use list_templates to find names and parameters.",
        "inputSchema": {"type": "object", "required": ["to", "name"], "properties": {
            "to": TO,
            "name": {"type": "string", "description": "Template name, e.g. hello_world."},
            "language": {"type": "string", "description": "Template language code, e.g. en_US, it. Default en_US."},
            "body_parameters": {"type": "array", "items": {"type": "string"},
                                "description": "Values for {{1}}, {{2}}... in the template body, in order."},
            "components": {"type": "array", "items": {"type": "object"},
                           "description": "Raw Graph API components (header, buttons). Overrides body_parameters."}}}}),
    "send_media": (tool_send_media, {
        "description": "Send an image, document, audio, video or sticker by public URL or uploaded media ID.",
        "inputSchema": {"type": "object", "required": ["to", "type"], "properties": {
            "to": TO,
            "type": {"type": "string", "enum": list(MEDIA_TYPES)},
            "link": {"type": "string", "description": "Public HTTPS URL of the file."},
            "media_id": {"type": "string", "description": "ID of media already uploaded to WhatsApp."},
            "caption": {"type": "string", "description": "Caption (image, document, video)."},
            "filename": {"type": "string", "description": "File name shown for documents."}}}}),
    "send_reaction": (tool_send_reaction, {
        "description": "React to a received message with an emoji. Empty emoji removes the reaction.",
        "inputSchema": {"type": "object", "required": ["to", "message_id", "emoji"], "properties": {
            "to": TO,
            "message_id": {"type": "string", "description": "ID of the message to react to."},
            "emoji": {"type": "string"}}}}),
    "mark_as_read": (tool_mark_as_read, {
        "description": "Mark a received message as read (blue ticks).",
        "inputSchema": {"type": "object", "required": ["message_id"], "properties": {
            "message_id": {"type": "string"}}}}),
    "list_templates": (tool_list_templates, {
        "description": "List the business account's message templates with status and body text.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["APPROVED", "PENDING", "REJECTED", "PAUSED"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200}}}}),
    "get_phone_number": (tool_get_phone_number, {
        "description": "Show the sending number: display number, verified name, quality rating, messaging tier.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {}}}),
    "list_incoming_messages": (tool_list_incoming, {
        "description": "Read received messages and delivery statuses saved by the webhook receiver.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {
            "from": {"type": "string", "description": "Only messages from this number."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Default 20."}}}}),
}


# ---------------------------------------------------------------- json-rpc / mcp

def tool_list():
    return [{"name": name, **spec} for name, (_, spec) in TOOLS.items()]


def call_tool(name, args):
    if name not in TOOLS:
        return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}
    try:
        result = TOOLS[name][0](args or {})
    except ToolError as e:
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
    text = json.dumps(result, ensure_ascii=False, indent=2)
    out = {"content": [{"type": "text", "text": text}], "isError": False}
    if isinstance(result, dict):
        out["structuredContent"] = result
    return out


def handle(msg):
    """Return a response dict, or None for notifications."""
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}
    if msg_id is None:  # notification: notifications/initialized, cancelled, ...
        return None

    def ok(result):
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err(code, message):
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    if method == "initialize":
        asked = params.get("protocolVersion")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return ok({"protocolVersion": version,
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                   "instructions": "Send and read WhatsApp messages through the official Cloud API. "
                                   "Free-form text only within 24h of the user's last message; "
                                   "otherwise send an approved template."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": tool_list()})
    if method == "tools/call":
        return ok(call_tool(params.get("name"), params.get("arguments")))
    return err(-32601, f"Method not found: {method}")


def serve(stdin=sys.stdin, stdout=sys.stdout):
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            try:
                resp = handle(msg)
            except Exception as e:  # never kill the server on one bad request
                resp = {"jsonrpc": "2.0", "id": msg.get("id"),
                        "error": {"code": -32603, "message": f"Internal error: {e}"}}
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()


if __name__ == "__main__":
    serve()
