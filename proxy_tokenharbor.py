#!/usr/bin/env python3
"""Local forwarding proxy: OpenMinion -> TokenHarbor, without holding the key in config.

Why this exists: OpenMinion needs an API key for its TokenHarbor provider,
but the key should never be written into any file, config, env var dump, log, or
chat message. This proxy sits between OpenMinion and the provider:

    OpenMinion --POST /chat/completions--> http://127.0.0.1:<port>
        --proxy attaches the key per request-->
            https://tokenharbor.ai/v1/chat/completions

Auth, two paths (tried in order):
  1. Under Muse, the key lives in the Secure Vault (custom.tokenharbor); the proxy
     asks authd for a fresh surrogate per request and Sentinel swaps in the real
     key on approved egress. The surrogate itself is never logged.
  2. Anywhere else, the key comes from the environment: TOKENHARBOR_API_KEY.
     Export it in your shell; never commit it to the repo.

The proxy deliberately drops any Authorization header OpenMinion sends (the
configured key is just the placeholder "via-local-proxy") and by default logs
only method, path, upstream status, byte counts and timings — never headers or
bodies. With PROXY_DEBUG_BODIES=1 it also logs full request/response bodies
(prompts and model text only, no credentials — the Authorization header is never
logged); that flag is for local debugging only and must stay off for shared runs.

Only free models are used (no payment). The proxy itself does not enforce that;
it forwards whatever model OpenMinion asks for, so keep the OpenMinion config
on a :free model (see README.md).

Usage:
    TOKENHARBOR_API_KEY=<your key> python3 proxy_tokenharbor.py [port]
    # run with the usual env quirk: keep the egress proxy vars, but sanitise
    # no_proxy so localhost is not routed through it:
    env no_proxy=localhost,127.0.0.1 NO_PROXY=localhost,127.0.0.1 python3 proxy_tokenharbor.py

Logs: proxy.log next to this file (request lines only, no secrets).
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
    from dynamic_credentials import add_surrogate_to_request as _vault_auth
    _USE_VAULT = True
except Exception:
    _vault_auth = None
    _USE_VAULT = False


def add_auth_to_request(req):
    """Attach the provider key to one forwarded request.

    Under Muse, a fresh Secure Vault surrogate per request. Anywhere else,
    TOKENHARBOR_API_KEY from the environment. The key value is never logged."""
    if _USE_VAULT:
        _vault_auth(req, "custom.tokenharbor", allowed_hosts=["tokenharbor.ai"])
    else:
        key = os.environ.get("TOKENHARBOR_API_KEY", "")
        if not key:
            raise RuntimeError(
                "set TOKENHARBOR_API_KEY (or run under Muse with custom.tokenharbor connected)"
            )
        req.add_header("Authorization", "Bearer " + key)

UPSTREAM = "https://tokenharbor.ai/v1"
HOST = "127.0.0.1"
DEFAULT_PORT = 18081
LOG_PATH = Path(__file__).resolve().parent / "proxy.log"


def log_line(text: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {text}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def upstream_url(path: str) -> str:
    """Map a localhost path onto the real OpenRouter path.

    OpenMinion posts to <base_url>/chat/completions, i.e. /chat/completions
    when base_url is http://127.0.0.1:18080, and GETs <base_url>/models.
    Both map under https://tokenharbor.ai/v1. A /v1/... path is passed
    through unchanged.
    """
    if path.startswith("/v1/"):
        return UPSTREAM + path[3:]
    return UPSTREAM + path


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep stdout clean; we log ourselves
        pass

    def do_GET(self):  # noqa: N802
        self._forward()

    def do_POST(self):  # noqa: N802
        self._forward()

    def _forward(self) -> None:
        started = time.monotonic()
        if self.path == "/health":
            body = b'{"ok": true}\n'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        url = upstream_url(self.path)
        # Debug summary only: model + shape of the request. Bodies and
        # headers are NEVER logged (the Authorization header carries a
        # surrogate that must stay out of every log). With
        # PROXY_DEBUG_BODIES=1, full request/response bodies are logged
        # too (they contain only prompts and model text — no credentials).
        self._debug_bodies = os.environ.get("PROXY_DEBUG_BODIES") == "1"
        try:
            payload = json.loads(body) if body else {}
            log_line(
                f"REQ {self.command} {self.path} model={payload.get('model')} "
                f"stream={payload.get('stream')} "
                f"msgs={len(payload.get('messages', []))} "
                f"tools={len(payload.get('tools', []) or [])} "
                f"bytes={len(body)}"
            )
            if self._debug_bodies:
                log_line(f"REQ-BODY {body.decode('utf-8', errors='replace')[:16000]}")
        except Exception:
            log_line(f"REQ {self.command} {self.path} bytes={len(body)} (unparsed)")

        req = urllib.request.Request(url, data=body or None, method=self.command)
        # Copy only safe headers; Authorization is replaced below and
        # hop-by-hop headers must not be forwarded. Accept-Encoding is
        # forced to identity: the SDK sends "gzip", the upstream then
        # gzips the body, but this proxy relays raw bytes while only
        # forwarding Content-Type — the SDK would receive gzip bytes
        # labelled as JSON and fail to parse them. (That is exactly what
        # happened on the first run: 200s with ~700 gzipped bytes, the
        # SDK treating each as a provider error and retrying.)
        for name, value in self.headers.items():
            if name.lower() in (
                "host",
                "authorization",
                "accept-encoding",
                "content-length",
                "connection",
                "proxy-authorization",
            ):
                continue
            req.add_header(name, value)
        req.add_header("Accept-Encoding", "identity")
        if body:
            req.add_header("Content-Type", "application/json")
        # The one authenticated step: fresh surrogate per request.
        add_auth_to_request(req)

        try:
            with urllib.request.build_opener().open(req, timeout=300) as resp:
                self._relay(resp, started)
        except urllib.error.HTTPError as exc:
            self._relay(exc, started)
        except Exception as exc:  # upstream unreachable, DNS, timeout...
            payload = json.dumps({"error": f"proxy upstream failed: {exc}"}).encode()
            log_line(f"{self.command} {self.path} -> 502 upstream-failed")
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    def _relay(self, resp, started: float) -> None:
        status = getattr(resp, "status", 200)
        content_type = resp.headers.get("Content-Type", "application/json")
        # Buffer the WHOLE upstream body first, then send it with an
        # explicit Content-Length. This is load-bearing: without
        # Content-Length (and without chunked encoding) an HTTP/1.1
        # keep-alive client has no way to know where the body ends, so
        # it reads until the connection closes or its read timeout hits.
        # The first version of this proxy streamed chunks with neither
        # header, and every SDK call hung for exactly the provider
        # timeout (300 s, then 120 s) before raising ReadTimeout — that
        # was the whole "5-minute stall" of attempts 2-4, not an SDK
        # bug. (The one tool execution in attempt 2 happened only
        # because a proxy restart closed the sockets mid-read.)
        # Buffering also keeps keep-alive working: with Content-Length
        # set, the client knows the body is complete and returns at
        # once. Upstream bodies here are a few KB, so buffering is
        # cheap; streaming (SSE) bodies are delivered whole once the
        # upstream closes, which the SDK tolerates.
        body = resp.read()
        total = len(body)
        preview = body[:500]
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(total))
        self.end_headers()
        if body:
            self.wfile.write(body)
            self.wfile.flush()
        elapsed = time.monotonic() - started
        log_line(
            f"{self.command} {self.path} -> {status} "
            f"{total} bytes in {elapsed:.1f}s "
            f"preview={preview[:400]!r}"
        )
        if getattr(self, "_debug_bodies", False):
            log_line(f"RESP-BODY {body.decode('utf-8', errors='replace')[:16000]}")


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    server = ThreadingHTTPServer((HOST, port), ProxyHandler)
    log_line(f"tokenharbor proxy listening on http://{HOST}:{port} -> {UPSTREAM}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
