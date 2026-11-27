"""Pair a public Solana devnet address with one private game launch."""

import argparse
import errno
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import os
import sys
import time

from solana_watch import public_address


ASSETS = Path(__file__).with_name("solana_pair")
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/pair.js": ("pair.js", "text/javascript; charset=utf-8"),
    "/pair.css": ("pair.css", "text/css; charset=utf-8"),
    "/mark.png": ("mark.png", "image/png"),
    "/wallets.js": ("vendor/wallets.js", "text/javascript; charset=utf-8"),
}


class PairSession(HTTPServer):
    allow_reuse_address = False

    def __init__(self, port=19465, preview=False, order_reader=None):
        super().__init__(("127.0.0.1", port), PairRequest)
        self.host = f"{'localhost' if preview else '127.0.0.1'}:{self.server_port}"
        self.origin = "http://" + self.host
        self.token = "" if preview else secrets.token_urlsafe(32)
        self.preview = preview
        self.order_reader = order_reader
        self.reviewed = None
        self.expires = time.monotonic() + 180
        self.selected = None
        self.timeout = 0.5

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        connection, peer = super().get_request()
        connection.settimeout(1)
        return connection, peer

    def run_pairing(self):
        while self.selected is None and time.monotonic() < self.expires:
            self.handle_request()
        if self.selected is None:
            raise TimeoutError("Wallet pairing expired. Start the clone again to pair.")
        return self.selected


class PairRequest(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=b"", content_type="text/plain; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get_all("Host") != [self.server.host]:
            return self.reply(403)
        file = FILES.get(self.path)
        if not file:
            return self.reply(404)
        path, mime = file
        content = (ASSETS / path).read_bytes()
        if self.path == "/" and self.server.preview:
            content = content.replace(b'data-mode="session"', b'data-mode="preview"', 1)
        if self.path == "/" and self.server.order_reader:
            content = content.replace(b'data-purchase="false"', b'data-purchase="true"', 1)
        self.reply(200, content, mime)

    def do_POST(self):
        session = self.server
        if self.path not in ("/pair", "/review") or (self.path == "/review" and not session.order_reader):
            return self.reply(404)
        if self.headers.get_all("Host") != [session.host] or self.headers.get_all("Origin") != [session.origin]:
            return self.reply(403)
        auth = self.headers.get_all("Authorization") or []
        if len(auth) != 1 or not auth[0].isascii() or not session.token or not hmac.compare_digest(auth[0], "Bearer "+session.token):
            return self.reply(403)
        if session.selected is not None or time.monotonic() >= session.expires:
            return self.reply(410)
        lengths = self.headers.get_all("Content-Length") or []
        if self.headers.get_all("Content-Type") != ["application/json"] or self.headers.get("Transfer-Encoding"):
            return self.reply(415)
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or len(lengths[0]) > 3 or not 1 <= int(lengths[0]) <= 256:
            return self.reply(400)
        try:
            payload = json.loads(self.rfile.read(int(lengths[0])))
            if not isinstance(payload, dict) or set(payload) != {"address", "chain"} or payload["chain"] != "solana:devnet":
                raise ValueError("Invalid watch account.")
            address = public_address(payload["address"])
        except (TypeError, ValueError):
            return self.reply(400)
        if time.monotonic() >= session.expires:
            return self.reply(410)
        if session.order_reader:
            try:
                sheet = session.order_reader(address)
            except LookupError:
                return self.reply(422)
            except (sqlite3.Error, ValueError, TypeError, OSError):
                return self.reply(503)
            if time.monotonic() >= session.expires:
                return self.reply(410)
            if self.path == "/review":
                session.reviewed = sheet
                return self.reply(200, json.dumps(sheet).encode(), "application/json")
            if sheet != session.reviewed:
                session.reviewed = None
                return self.reply(409)
        # Watching this address grants no payment authority.
        session.selected = address
        self.reply(200, b'{"paired":true}', "application/json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true", help="Show the screen without a game session.")
    parser.add_argument("--intent")
    parser.add_argument("--database", type=Path)
    args = parser.parse_args()
    if bool(args.intent) != bool(args.database) or (args.preview and args.intent):
        parser.error("Provide both the purchase intent and database for an active pairing session.")
    order_reader = None
    if args.intent:
        from functools import partial
        from solana_checkout import purchase_review
        if not args.database.is_file():
            sys.exit("The purchase database does not exist.")
        order_reader = partial(purchase_review, args.database, args.intent)
    try:
        with PairSession(19466 if args.preview else 19465, args.preview, order_reader) as session:
            if args.preview:
                session.serve_forever()
            else:
                locations = [Path(os.environ[key]) / "BraveSoftware/Brave-Browser/Application/brave.exe"
                             for key in ("ProgramFiles", "LOCALAPPDATA") if os.environ.get(key)]
                brave = next((path for path in locations if path.is_file()), None)
                if brave is None:
                    raise FileNotFoundError("Brave was not found in Program Files or LocalAppData.")
                subprocess.Popen([str(brave), session.origin + "/#" + session.token],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                print(session.run_pairing(), flush=True)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in (10013, 10048):
            sys.exit("The wallet pairing port is busy. Finish the open session or close its launcher and try again.")
        sys.exit(f"Wallet pairing unavailable. {exc}")


if __name__ == "__main__":
    main()
