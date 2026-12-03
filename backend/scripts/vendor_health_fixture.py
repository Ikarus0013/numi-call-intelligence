#!/usr/bin/env python
"""Serve a canned ``/healthz/model-vendors`` response and run a command at it.

NUM-1743 done-when #3/#4. ``probe_model_vendors.py`` is the thing that is
supposed to turn a silent summary outage into a failed CI run, so the claims
that matter are "it fires on a real degradation" and "it does NOT fire on a
deploy warmup window". Both are claims about behaviour over HTTP, and neither
can be observed against the live endpoint - prod is (correctly) green, and the
one thing we must not do to prove a monitor works is break production.

So: bind an ephemeral port, serve one of the fixture payloads below at
``/healthz/model-vendors``, run the given command with ``{url}`` substituted,
and exit with the command's exit code. The probe does a real DNS-free TCP
connect, a real GET, a real parse, and reaches a real verdict. Nothing is
mocked inside the probe and nothing is stubbed out of its code path.

Binding before spawning the child is the point of running the command here
rather than backgrounding a server in the workflow: there is no readiness
sleep, no port collision between concurrent runs, and no orphaned process to
clean up.

Every payload here is copied from the shape the live endpoint actually served
on 2026-11-05, with one field changed per case:

    {"status":"ok","vendors":[
      {"name":"meeting-summary-llm","configured":true,"external":true,"ok":true,"detail":"ok"},
      {"name":"embeddings","configured":true,"external":false,"ok":true,
       "detail":"ok (/health; endpoint serves no /models route)"}]}

Usage:
    python scripts/vendor_health_fixture.py --case summary_down -- \
        python scripts/probe_model_vendors.py --url {url} --attempts 2
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HEALTH_PATH = "/healthz/model-vendors"


def _vendor(name: str, *, configured=True, external=False, ok=True, detail="ok"):
    return {
        "name": name,
        "configured": configured,
        "external": external,
        "ok": ok,
        "detail": detail,
    }


def _embeddings(ok=True, detail="ok (/health; endpoint serves no /models route)"):
    return _vendor("embeddings", external=False, ok=ok, detail=detail)


# case -> (http_status, body). A body that is not a dict is served verbatim as
# bytes, which is how the non-JSON cases are expressed.
CASES: dict[str, tuple[int, object]] = {
    # The control. Must stay exit 0, or "it catches everything" would just mean
    # "it fails on anything".
    "ok": (
        200,
        {
            "status": "ok",
            "vendors": [
                _vendor("meeting-summary-llm", external=True),
                _embeddings(),
            ],
        },
    ),
    # Mistral unreachable: the third-party incident this ticket exists for.
    "summary_down": (
        503,
        {
            "status": "degraded",
            "vendors": [
                _vendor(
                    "meeting-summary-llm",
                    external=True,
                    ok=False,
                    detail="unreachable (ConnectTimeout)",
                ),
                _embeddings(),
            ],
        },
    ),
    # Key revoked / rotated / spend-capped. Same user-visible symptom, entirely
    # different runbook, so the probe must surface the detail string.
    "summary_credentials": (
        503,
        {
            "status": "degraded",
            "vendors": [
                _vendor(
                    "meeting-summary-llm",
                    external=True,
                    ok=False,
                    detail="credentials rejected (HTTP 401) - check MEETING_LLM_API_KEY",
                ),
                _embeddings(),
            ],
        },
    ),
    # The blind spot, and the reason done-when #1 says "not just overall
    # status": HTTP 200, status "ok", and every summary failing at the call
    # site. An overall-status-only monitor passes this forever.
    "summary_not_configured": (
        200,
        {
            "status": "ok",
            "vendors": [
                _vendor(
                    "meeting-summary-llm",
                    configured=False,
                    ok=False,
                    detail="MEETING_LLM_BASE_URL is unset",
                ),
                _embeddings(),
            ],
        },
    ),
    # Coverage loss by rename. Also HTTP 200 + "ok".
    "summary_absent": (
        200,
        {"status": "ok", "vendors": [_embeddings()]},
    ),
    # Degraded, but not the vendor we watch. Still an alert (done-when #1 says
    # status != ok), with a runbook that points at NUM-1704 instead.
    "embeddings_degraded": (
        503,
        {
            "status": "degraded",
            "vendors": [
                _vendor("meeting-summary-llm", external=True),
                _embeddings(ok=False, detail="unreachable (ConnectError)"),
            ],
        },
    ),
    # A booting app behind the edge. CANNOT PROBE, not a vendor verdict.
    "edge_error": (502, b"<html><head><title>502 Bad Gateway</title></head></html>"),
    # Right status, wrong endpoint - what you get by pointing this at /health.
    "wrong_endpoint": (200, {"status": "ok"}),
}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
        cfg = self.server.fixture  # type: ignore[attr-defined]
        if self.path != HEALTH_PATH:
            self.send_response(404)
            self.end_headers()
            return

        cfg["served"] += 1
        case = cfg["case"]
        if cfg["then_case"] and cfg["served"] > cfg["flip_after"]:
            case = cfg["then_case"]
        status, body = CASES[case]
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        ctype = "text/html" if isinstance(body, bytes) else "application/json"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *a):
        # One line per request, to stderr, so the CI log shows the sequence a
        # flip-after case served. The default format is noisier than useful.
        sys.stderr.write(
            "fixture: request %d -> %s\n"
            % (self.server.fixture["served"], fmt % a)  # type: ignore[attr-defined]
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", required=True, choices=sorted(CASES))
    parser.add_argument(
        "--then-case",
        choices=sorted(CASES),
        help="switch to this case after --flip-after requests. This is how the "
        "warmup window is reproduced: serve edge_error, then ok.",
    )
    parser.add_argument("--flip-after", type=int, default=1)
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="after `--`: the command to run. `{url}` is replaced with the "
        "fixture's health URL.",
    )
    args = parser.parse_args(argv)

    command = [a for a in args.command if a != "--"]
    if not command:
        parser.error("no command given after `--`")

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    server.fixture = {  # type: ignore[attr-defined]
        "case": args.case,
        "then_case": args.then_case,
        "flip_after": args.flip_after,
        "served": 0,
    }
    url = f"http://127.0.0.1:{server.server_port}{HEALTH_PATH}"
    threading.Thread(target=server.serve_forever, daemon=True).start()

    plan = f"case={args.case}"
    if args.then_case:
        plan += f" then {args.then_case} after {args.flip_after} request(s)"
    print(f"fixture serving {url} ({plan})", flush=True)

    cmd = [a.replace("{url}", url) for a in command]
    print(f"$ {' '.join(cmd)}", flush=True)
    rc = subprocess.run(cmd).returncode
    served = server.fixture["served"]  # type: ignore[attr-defined]
    server.shutdown()
    print(f"fixture served {served} request(s); command exited {rc}", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
