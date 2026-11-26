# whatsapp-cloud-api-mcp

An MCP server that lets Claude, Cursor or any MCP client send and read WhatsApp messages through Meta's official **Cloud API**. It doesn't use WhatsApp Web scraping or an unofficial client, so your number isn't at risk of a ban.

- **One file, no dependencies.** It needs only the Python 3.9+ standard library, so there's nothing to `pip install` and nothing in your supply chain to audit.
- **Safe to give an agent.** You can set a recipient allowlist, use a dry-run mode, and Graph API errors come back with a plain-language hint (for example, the 24-hour window is closed, so use a template).
- **Two-way.** An optional webhook receiver stores incoming messages and delivery statuses, and the agent reads them with `list_incoming_messages`.

## Tools

| Tool | What it does |
|---|---|
| `send_text` | Free-form text, with optional quote-reply. Only works within 24h of the user's last message. |
| `send_template` | Approved template with `{{1}}…` parameters. Use it to start a conversation. |
| `send_media` | Image, document, audio, video or sticker, from a URL or a media ID. |
| `send_reaction` | Emoji reaction to a message. |
| `mark_as_read` | Blue ticks. |
| `list_templates` | Your templates with their status and body text. |
| `get_phone_number` | Display number, verified name, quality rating and messaging tier. |
| `list_incoming_messages` | Messages and statuses saved by `webhook.py`. |

## Setup

1. In [Meta for Developers](https://developers.facebook.com/apps), create an app of type **Business** and add the **WhatsApp** product. Meta gives you a test number for free.
2. On *WhatsApp → API Setup*, copy the **Phone number ID** and the **WhatsApp Business Account ID**. Add your own phone as a test recipient.
3. Create a token. The temporary one on that page lasts 24h. For anything long-lived, create a **System User** in Business Settings with the `whatsapp_business_messaging` and `whatsapp_business_management` permissions.

### Claude Desktop / Claude Code

```json
{
  "mcpServers": {
    "whatsapp": {
      "command": "python3",
      "args": ["/path/to/whatsapp_mcp.py"],
      "env": {
        "WHATSAPP_TOKEN": "EAAG...",
        "WHATSAPP_PHONE_NUMBER_ID": "123456789012345",
        "WHATSAPP_BUSINESS_ACCOUNT_ID": "987654321098765",
        "WHATSAPP_ALLOWED_RECIPIENTS": "+393331234567"
      }
    }
  }
}
```

In Claude Code you can add it in one line:

```bash
claude mcp add whatsapp -e WHATSAPP_TOKEN=EAAG... -e WHATSAPP_PHONE_NUMBER_ID=123... -- python3 /path/to/whatsapp_mcp.py
```

### Configuration

| Variable | |
|---|---|
| `WHATSAPP_TOKEN` | Required. Access token. |
| `WHATSAPP_PHONE_NUMBER_ID` | Required. The sending number's ID (not the phone number itself). |
| `WHATSAPP_BUSINESS_ACCOUNT_ID` | Needed for `list_templates`. |
| `WHATSAPP_API_VERSION` | Graph API version. Default `v23.0`. |
| `WHATSAPP_ALLOWED_RECIPIENTS` | Comma-separated numbers. Sends to any other number are refused. Recommended. |
| `WHATSAPP_DRY_RUN` | Set to `1` to return the request that would be sent without sending it. Good for evals and demos. |
| `WHATSAPP_INBOX` | JSONL file shared with the webhook. Default `./inbox.jsonl`. |

## Receiving messages (optional)

```bash
WHATSAPP_VERIFY_TOKEN=pick-anything WHATSAPP_APP_SECRET=... WHATSAPP_INBOX=/var/lib/wa/inbox.jsonl PORT=8080 python3 webhook.py
```

Meta only calls public HTTPS URLs, so put the webhook behind Caddy, nginx or a tunnel (`cloudflared`, `ngrok`). Then, under *WhatsApp → Configuration → Webhook*, enter the URL and the same verify token, and subscribe to `messages`. Every POST is checked against `X-Hub-Signature-256` using your app secret. Always set `WHATSAPP_APP_SECRET` in production.

Point the MCP server's `WHATSAPP_INBOX` at the same file.

## The 24-hour rule

WhatsApp only allows free-form messages within 24 hours of the user's last message to you. Outside that window you have to send an approved template, and Meta bills per template message by category and country. `send_text` returns error `131047` with that hint, so the agent knows to switch to `send_template` without you writing it into the prompt.

## Tests

```bash
python3 -m unittest -v
```

The tests mock the Graph API, so no network access or credentials are needed.

## License

MIT
