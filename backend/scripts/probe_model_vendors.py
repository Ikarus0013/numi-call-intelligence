#!/usr/bin/env python
"""Outage probe for ``/healthz/model-vendors`` (NUM-1743, NUM-1699 AC4).

Why this exists. ``/healthz/model-vendors`` has done a real outbound probe of
both model endpoints since NUM-1699, and ``app/core/model_vendors.py`` says in
its own docstring that the endpoint is "watched by Uptime-Kuma, so an outage
pages us rather than showing up weeks later as inexplicably empty insights".
That watcher was never configured. Every reference to the path in the repo was
inside ``num1699-summary-cutover.yml``, which is ``workflow_dispatch`` only, so
the endpoint was a health signal nobody consumed - the same shape as the
compose ``healthcheck`` that correctly said ``unhealthy`` for 30 days while
bge-m3 crash-looped 43,399 times (NUM-1702/NUM-1704).

It stopped being theoretical on 2026-11-05: ``mode=cutover`` ran, so meeting
summaries are now served by ``api.mistral.ai``. A path that previously could
only fail if a box we own fell over can now fail because of a third party's
incident, a revoked key, or a spend cap - and the user-visible symptom is
summaries quietly stopping, not an error anyone sees.

WHAT IT ASSERTS, and why each one is here.

1. HTTP reachability of the health path itself. Separated from the verdict on
   purpose: see the CANNOT-PROBE note below.
2. Overall ``status == "ok"``. 503 + ``"degraded"`` means at least one
   *configured* vendor is unreachable or rejected our credentials.
3. ``meeting-summary-llm`` is present in the payload at all. If that entry is
   ever renamed in ``probe_vendors()``, a monitor that only reads the overall
   status keeps passing while covering nothing - losing coverage silently is
   the exact disease this ticket is about, so it is loud.
4. ``meeting-summary-llm`` is ``configured: true``. This is the blind spot that
   makes assertion 2 insufficient, and it is why done-when #1 says "not just
   overall status": ``probe_vendors()`` reports an *unset* base URL as
   ``configured: false, ok: false``, and ``model_vendors_health`` deliberately
   does NOT count unconfigured endpoints as degraded (embeddings had to stay
   inert-by-default, NUM-1049). So an empty ``MEETING_LLM_BASE_URL`` - exactly
   what ``mode=rollback`` leaves behind if the compose default is ever dropped,
   or a fat-fingered .env edit - takes every summary down while the health
   endpoint serves ``{"status": "ok"}`` and HTTP 200.
5. ``meeting-summary-llm`` is ``ok: true``.

CANNOT-PROBE IS NOT A VENDOR VERDICT, and conflating the two sends whoever
reads the alert to the wrong system. A 502 from a restarting api, a DNS failure
from the runner, or an HTML error page from the edge all mean "the check did not
run"; none of them is evidence about Mistral. They exit 3 with their own
message, copied from the wording ``num1704-embeddings-monitor.yml`` already
uses, rather than being dressed up as a summary outage.

WARMUP TOLERANCE. ``docker compose up -d api`` leaves a window where the app is
still booting: the health path 502s, and then answers before the first vendor
call has necessarily succeeded. PR #749 fixed exactly this false positive in the
cutover gate, which single-shotted ``grep status:ok`` into that window and
printed the rollback instruction on a healthy flip. So this probe polls: any
non-OK verdict is retried, and only a verdict that *persists* across the whole
budget pages. That also absorbs a single transient connect timeout inside
``_probe_one``, which would otherwise read as a vendor outage. The default
budget (8 attempts, 15s apart) is sized to outlast an api recreate.

Deliberate non-goals:

* No assertion that summaries are *external*. ``mode=rollback`` points them
  back at the box, which is a legitimate state, and asserting otherwise would
  page on a correct rollback.
* No embeddings-specific assertion beyond the overall status. That endpoint has
  a far stronger probe in ``scripts/probe_embeddings.py`` (real vectors of the
  configured width); duplicating a weaker version here would double-page and
  the runbook below routes embeddings degradation to NUM-1704 instead.
* No token-spending call. ``/healthz/model-vendors`` GETs vendor metadata, so
  this is free to run on a cron.

Exit codes (``drift_alert.py`` convention - non-zero fails the run, and a
failed run is the notification):
    0  OK
    2  ALERT. A vendor verdict: summaries are down or degraded right now.
    3  CANNOT PROBE. No verdict was obtained. Investigate the api/edge first.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

DEFAULT_URL = "https://api.numigtm.com/healthz/model-vendors"

# The vendor whose outage this monitor exists for. A name, not an index: the
# order of `probe_vendors()` is not a contract.
SUMMARY_VENDOR = "meeting-summary-llm"

EXIT_OK = 0
EXIT_ALERT = 2
EXIT_CANNOT_PROBE = 3

# Only these codes carry a payload worth reading. 200 = ok, 503 = degraded;
# `model_vendors_health` sets no others. Anything else is the edge, the proxy,
# or a booting app talking, not a vendor verdict.
VERDICT_HTTP_CODES = (200, 503)


@dataclass(frozen=True)
class Verdict:
    code: int
    reason: str
    message: str


def _get(url: str, timeout: float) -> tuple[int, bytes]:
    """GET *url*, treating a 503 as a response rather than an exception.

    ``model_vendors_health`` answers 503 when a configured vendor is degraded,
    which is the single most important payload this probe reads - so an
    HTTPError is unwrapped instead of raised. Other transport failures
    propagate to the caller, which turns them into CANNOT-PROBE.
    """
    req = urllib.request.Request(
        url, headers={"User-Agent": "numi-num1743-vendor-health-probe"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        # HTTPError *is* a response. `.read()` works and carries the JSON body.
        return exc.code, exc.read()


def probe_once(url: str, timeout: float, vendor: str = SUMMARY_VENDOR) -> Verdict:
    """One fetch + one verdict. Never raises."""
    try:
        status, raw = _get(url, timeout)
    except Exception as exc:  # noqa: BLE001 - every transport failure is one class here
        # Report the exception class, not str(exc): urllib embeds the full URL,
        # and on a misconfigured endpoint that can carry a query credential
        # into a CI log (same rule as `model_vendors._probe_one`).
        return Verdict(
            EXIT_CANNOT_PROBE,
            "health_path_unreachable",
            f"{url} is unreachable ({type(exc).__name__}). The check did not run.",
        )

    if status not in VERDICT_HTTP_CODES:
        return Verdict(
            EXIT_CANNOT_PROBE,
            "unexpected_http_status",
            f"{url} answered HTTP {status}; only {VERDICT_HTTP_CODES} carry a "
            "vendor verdict. The check did not run.",
        )

    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return Verdict(
            EXIT_CANNOT_PROBE,
            "unparseable_body",
            f"{url} answered HTTP {status} with a body that is not JSON "
            f"({len(raw)} bytes). An edge error page looks like this. The "
            "check did not run.",
        )

    return evaluate(payload, http_status=status, vendor=vendor)


def evaluate(
    payload: object, *, http_status: int, vendor: str = SUMMARY_VENDOR
) -> Verdict:
    """Turn one ``/healthz/model-vendors`` payload into a verdict.

    Split out from the fetch so the whole truth table is unit-testable without
    a server (tests/test_probe_model_vendors.py).
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("vendors"), list):
        return Verdict(
            EXIT_CANNOT_PROBE,
            "unexpected_schema",
            "the response has no `vendors` list, so this is not "
            "/healthz/model-vendors. The check did not run.",
        )

    vendors = [v for v in payload["vendors"] if isinstance(v, dict)]
    summary = next((v for v in vendors if v.get("name") == vendor), None)
    overall = payload.get("status")
    inventory = ", ".join(
        f"{v.get('name')}(configured={v.get('configured')} ok={v.get('ok')} "
        f"detail={v.get('detail')!r})"
        for v in vendors
    )

    if summary is None:
        # Not an outage - a loss of coverage, which is worse, because it is
        # indistinguishable from health to anything reading the overall status.
        return Verdict(
            EXIT_ALERT,
            "summary_vendor_absent",
            f"no `{vendor}` entry in the payload, so nothing here is watching "
            f"the summary path. Vendors reported: [{inventory}].",
        )

    if not summary.get("configured"):
        return Verdict(
            EXIT_ALERT,
            "summary_vendor_not_configured",
            f"`{vendor}` reports configured=false (detail: "
            f"{summary.get('detail')!r}), so every meeting summary is failing "
            f"at the call site - and the endpoint still reports "
            f"status={overall!r} with HTTP {http_status}, because an "
            "unconfigured vendor is deliberately not counted as degraded.",
        )

    if not summary.get("ok"):
        return Verdict(
            EXIT_ALERT,
            "summary_vendor_down",
            f"`{vendor}` is degraded: {summary.get('detail')!r} "
            f"(external={summary.get('external')}).",
        )

    if overall != "ok":
        # Summaries are fine, so something else in the payload is not. Today
        # that can only be embeddings, but phrase it off the payload rather
        # than off that assumption.
        bad = [
            v.get("name")
            for v in vendors
            if v.get("configured") and not v.get("ok")
        ]
        return Verdict(
            EXIT_ALERT,
            "other_vendor_degraded",
            f"status={overall!r} (HTTP {http_status}) with `{vendor}` healthy. "
            f"Degraded: {bad or 'none named'}. Vendors: [{inventory}].",
        )

    return Verdict(EXIT_OK, "ok", f"status=ok, `{vendor}` ok. Vendors: [{inventory}].")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--vendor", default=SUMMARY_VENDOR)
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="per-attempt HTTP timeout. The endpoint's own vendor probe has an "
        "8s budget per vendor, so this must be comfortably above it.",
    )
    parser.add_argument(
        "--attempts",
        type=int,
        default=8,
        help="a non-OK verdict is retried this many times before it pages. "
        "Sized to outlast an api recreate; see the warmup note in the header.",
    )
    parser.add_argument(
        "--retry-delay",
        type=float,
        default=15.0,
        help="seconds between attempts.",
    )
    args = parser.parse_args(argv)

    print(f"probing {args.url} (vendor under watch: {args.vendor})")
    verdict = Verdict(
        EXIT_CANNOT_PROBE, "no_attempt_made", "attempts was <= 0; nothing ran."
    )
    for attempt in range(1, max(args.attempts, 1) + 1):
        verdict = probe_once(args.url, args.timeout, args.vendor)
        print(
            f"attempt {attempt}/{args.attempts}: exit={verdict.code} "
            f"reason={verdict.reason} - {verdict.message}"
        )
        if verdict.code == EXIT_OK:
            break
        if attempt < args.attempts:
            # Retrying a bad verdict is the warmup tolerance. A real outage
            # survives the whole budget; a deploy window does not.
            time.sleep(args.retry_delay)

    print(f"reason={verdict.reason}")
    if verdict.code == EXIT_OK:
        print("OK: the summary vendor answers and no configured vendor is degraded.")
    return verdict.code


if __name__ == "__main__":
    sys.exit(main())
