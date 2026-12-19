"""A tiny webhook receiver for trying the gateway locally. It needs nothing but Python.

    python tools/webhook_receiver.py --secret whsec_... --port 9000

Register http://127.0.0.1:9000/hook as a webhook endpoint (development mode allows http and localhost), then issue an
invoice or send a ping. For every message it checks the signature and prints what arrived. It also shows the two
things a real receiver must do: reject a bad signature, and ignore a delivery id it has already seen.
"""

import argparse
import hashlib
import hmac
import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

TOLERANCE_SECONDS = 300
seen_deliveries = set()


def signature_ok(secret: str, body: bytes, header: str) -> bool:
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        timestamp, given = int(parts["t"]), parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs(time.time() - timestamp) > TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, given)


def make_handler(secret: str):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if not signature_ok(secret, body, self.headers.get("X-Gateway-Signature", "")):
                print("REJECTED: bad or missing signature")
                return self.reply(401)
            message = json.loads(body)
            if message["id"] in seen_deliveries:
                print(f"duplicate {message['id']}: ignored")
                return self.reply(200)
            seen_deliveries.add(message["id"])
            invoice = message.get("data", {}).get("invoice")
            detail = f"invoice {invoice['number']} is {invoice['status']} (counter {invoice['counter']})" if invoice else "(no invoice)"
            print(f"OK  {message['event']:<18} {detail}  delivery={message['id']}")
            self.reply(200)

        def reply(self, code):
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    return Handler


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--secret", required=True)
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()
    print(f"Listening on http://127.0.0.1:{args.port}/hook  (Ctrl-C to stop)")
    HTTPServer(("127.0.0.1", args.port), make_handler(args.secret)).serve_forever()
