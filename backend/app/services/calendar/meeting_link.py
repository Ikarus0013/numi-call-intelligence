"""Turn a Google Calendar event into a joinable meeting link + platform (NUM-1249).

The platform detection here is a **faithful mirror** of the Vexa orchestrator's
``deploy/vexa-bot/orchestrator/orchestrator.py`` (``_detect_platform`` /
``parse_meeting``): the same URL shape must resolve to the same
``(platform, native_meeting_id, passcode)`` whether the join is triggered by a
user pasting a link (bot-invite proxy) or by this calendar auto-join path. The
two services are separate deployables (this runs inside the FastAPI backend, the
orchestrator ships in ``deploy/vexa-bot``) so we cannot import across them; if the
detection rules change in one, change them in the other. The Meet-code regex and
host checks below are copied verbatim from that file for exactly that reason.

Extraction precedence for the join URL on a calendar event:
  1. ``conferenceData.entryPoints`` with ``entryPointType == "video"`` — the
     structured, canonical field Google/Meet and Teams add-ins both populate.
  2. ``hangoutLink`` — the legacy top-level Meet URL (Meet only).
  3. A known meeting host found by scanning ``description`` then ``location`` —
     covers Teams invites that only drop a raw "Join" URL in the body.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

# --- orchestrator-mirrored platform detection --------------------------------
# Copied verbatim from deploy/vexa-bot/orchestrator/orchestrator.py so a Meet /
# Teams URL resolves identically on both the bot-invite and calendar paths.

# A standard Google Meet code is xxx-yyyy-zzz (3-4-3 letters). Vexa's google_meet
# bot wants THAT code as native_meeting_id, not the full join URL — and since
# NUM-1600 no platform sends a URL as its id. Anchored to the START of the parsed path:
# searching the raw string would make https://evil.com/meet.google.com/abc-defg-hij
# resolve as a Meet room (NUM-1337).
_MEET_CODE_RE = re.compile(r"^([a-z]{3}-[a-z]{4}-[a-z]{3})(?:/|$)", re.I)

# Hosts we actually route. Anything else is an unknown/non-joinable conferencing
# provider (Zoom, Webex, a raw dial-in) and must NOT be coerced to a platform.
_KNOWN_HOSTS = ("meet.google.com", "teams.microsoft.com", "teams.live.com")

# Hostnames we are willing to reason about at all. Anything outside this charset
# (an IDN escape, whitespace, a stray delimiter) is rejected rather than
# normalized: we would be guessing at what Chromium resolves, and Vexa drives
# Chromium.
_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")

# First absolute http(s) URL in a blob (used to mine the description/location).
_URL_RE = re.compile(r"https?://[^\s<>\"')\\]+", re.I)

# Anything with a scheme or a scheme-relative authority. Used to tell a real
# opaque Teams id ("19:abc@thread.tacv2") from a URL smuggled into that field.
_URLISH_RE = re.compile(r"^\s*(?:[a-z][a-z0-9+.-]*:)?//", re.I)


def known_host(url: str | None) -> str | None:
    """The entry of :data:`_KNOWN_HOSTS` that *url*'s authority actually is, else ``None``.

    A real allowlist, not a substring test (NUM-1337). The URL is parsed, the
    hostname is read from the authority alone — so userinfo, path, query and
    fragment can never smuggle a known host in — lowercased, and matched by
    equality or as a true subdomain. The scheme must be ``https``.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() != "https":
        return None
    # Chromium reads a backslash in the authority as a separator and Python does
    # not, so "https://evil.com\\@teams.microsoft.com/" parses as Teams here and
    # navigates to evil.com there. Refuse to guess which one is right.
    if "\\" in parts.netloc:
        return None
    try:
        host = parts.hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.rstrip(".").lower()
    if not _HOSTNAME_RE.match(host):
        return None
    for candidate in _KNOWN_HOSTS:
        if host == candidate or host.endswith("." + candidate):
            return candidate
    return None


# --- Teams native ids (NUM-1600) ---------------------------------------------
# A Teams native_meeting_id used to be the whole join URL. Vexa caps that field at
# 255 chars, and a real enterprise invite carries a ?context={"Tid":…} payload that
# routinely clears it — so every such meeting died at `POST /bots` with a 422 before
# any browser work started (found live 09-07). The id is an IDENTITY, not a
# navigation target: the orchestrator sends the URL itself on Vexa's `meeting_url`
# passthrough. Both id forms below are the vendor's own, read out of the pinned
# vexaai/vexa-bot:v0.12.16 image (evidence: run 34164466023, step A2).
_TEAMS_THREAD_RE = re.compile(r"19:meeting_[^@%\s/]+@thread\.v2", re.I)
_TEAMS_MEET_DIGITS_RE = re.compile(r"^/meet/(\d{10,15})/?$")


def teams_native_id(url: str) -> str:
    """The compact, slash-free Teams identity for *url*.

    Precedence mirrors the vendor: the ``/meet/<digits>`` short-link id, then the
    ``19:meeting_…@thread.v2`` thread id its deep link carries, then a stable
    ``sha256(url)[:16]`` for anything else (channel meetings on @thread.tacv2, and
    shapes Teams has not shown us yet). Never longer than 255, never contains a
    ``/`` — the two properties whose absence made Teams unjoinable and the bot
    un-stoppable.
    """
    url = (url or "").strip()
    parts = urlsplit(url)
    m = _TEAMS_MEET_DIGITS_RE.match(parts.path or "")
    if m:
        return m.group(1)
    if (parts.path or "").rstrip("/") in ("/v2", ""):
        m = _TEAMS_MEET_DIGITS_RE.match(urlsplit("https://x" + (parts.fragment or "")).path)
        if m:
            return m.group(1)
    thread = _TEAMS_THREAD_RE.search(unquote(url))
    if thread:
        # Case preserved: the thread id's payload is base64-ish and significant.
        return thread.group(0)
    return hashlib.sha256(url.encode()).hexdigest()[:16]


def detect_platform(meeting_url: str) -> tuple[str, str] | None:
    """Infer ``(platform, native_meeting_id)`` from a recognized meeting-URL shape,
    or ``None`` if the host is not one we route.

    Mirrors the orchestrator's ``_detect_platform``. Google Meet yields the bare
    ``xxx-yyyy-zzz`` code (Vexa's Meet bot wants the code, not the URL); Teams
    yields the compact identity from :func:`teams_native_id` (NUM-1600), with the
    join URL travelling separately — the orchestrator re-derives both from the URL
    it is given, so the two services agree without this one having to guess at a
    short link it cannot resolve.
    """
    url = (meeting_url or "").strip()
    host = known_host(url)
    if host is None:
        return None
    path = urlsplit(url).path
    if host == "meet.google.com":
        m = _MEET_CODE_RE.match(path.lstrip("/"))
        if m:
            return "google_meet", m.group(1).lower()
        # A Meet URL we couldn't decompose (e.g. /lookup/, /_meet/). Still route to
        # the google_meet path with a best-effort code so Vexa (not us) rejects it
        # loudly, rather than mis-sending it to the Teams bot.
        tail = path.strip("/")
        return "google_meet", tail or url
    return "teams", teams_native_id(url)


def parse_meeting(
    meeting_url: str,
    platform: str = "teams",
    native_meeting_id: str = "",
    passcode: str = "",
) -> dict | None:
    """Resolve ``(platform, native_meeting_id, passcode)`` for a POST /bots call,
    or ``None`` when the target is not a host we route.

    Faithful mirror of the orchestrator's ``parse_meeting`` — precedence:
      1. caller-resolved ``native_meeting_id`` is trusted with their platform,
         unless the id is itself a URL: Vexa embeds the id in a URL template and
         in the DELETE path, so an unvetted URL in that field is the NUM-1337
         defect by another door even now that the id is no longer navigated
         (NUM-1600);
      2. else auto-detect from the URL host;
      3. else reject. There is no "assume Teams" fallback any more — handing the
         bot an arbitrary URL as a native id is exactly how a headless Chromium
         on our egress IP ends up at an attacker's origin.
    """
    if native_meeting_id:
        if _URLISH_RE.match(native_meeting_id) and known_host(native_meeting_id) is None:
            return None
        return {
            "platform": platform or "teams",
            "native_meeting_id": native_meeting_id,
            "passcode": passcode or None,
        }
    detected = detect_platform(meeting_url)
    if detected is None:
        return None
    return {
        "platform": detected[0],
        "native_meeting_id": detected[1],
        "passcode": passcode or None,
    }


# --- calendar-event link extraction ------------------------------------------


@dataclass(frozen=True)
class UpcomingEventLink:
    """The join details extracted from one calendar event.

    ``platform`` / ``native_meeting_id`` are set only when the link maps to a host
    we actually route (Meet or Teams); an unknown/absent link leaves them ``None``
    so the dispatcher never fabricates a join for a Zoom/Webex/dial-in event.
    """

    video_link: str | None
    platform: str | None
    native_meeting_id: str | None
    passcode: str | None


def _video_entry_point(conference_data: dict) -> dict | None:
    """The first ``entryPointType == "video"`` entry point, if any."""
    if not isinstance(conference_data, dict):
        return None
    for ep in conference_data.get("entryPoints") or []:
        if isinstance(ep, dict) and ep.get("entryPointType") == "video" and ep.get("uri"):
            return ep
    return None


def _first_known_url(text: str | None) -> str | None:
    """First absolute URL in *text* whose parsed host is one we route.

    *text* here is an invite description or location — attacker-controlled the
    moment someone knows the user's email address, so the host test is
    :func:`known_host`, never a substring match (NUM-1337).
    """
    if not text:
        return None
    for match in _URL_RE.finditer(text):
        url = match.group(0).rstrip(".,);]}>")
        if known_host(url):
            return url
    return None


def _extract_passcode(video_ep: dict | None) -> str | None:
    """Best-effort passcode from a video entry point. Meet almost never sets one;
    Teams add-ins occasionally carry ``passcode`` / ``password`` / ``pin``."""
    if not video_ep:
        return None
    for key in ("passcode", "password", "pin", "accessCode"):
        val = video_ep.get(key)
        if val:
            return str(val)
    return None


def extract_meeting_link(event: dict) -> UpcomingEventLink:
    """Extract the join link + routing details from a Google Calendar event dict.

    Applies the extraction precedence documented at module top, then runs the
    resolved URL through the orchestrator-mirrored :func:`detect_platform`. Returns
    ``video_link=None`` when the event has no recognizable conferencing link.
    """
    conference_data = event.get("conferenceData") or {}
    video_ep = _video_entry_point(conference_data)

    link: str | None = None
    passcode: str | None = None

    if video_ep:
        link = video_ep.get("uri")
        passcode = _extract_passcode(video_ep)
    if not link:
        link = event.get("hangoutLink") or None
    if not link:
        link = _first_known_url(event.get("description")) or _first_known_url(
            event.get("location")
        )

    if not link:
        return UpcomingEventLink(
            video_link=None, platform=None, native_meeting_id=None, passcode=None
        )

    detected = detect_platform(link)
    if detected is None:
        # A conferencing URL we don't route (Zoom/Webex/...). Keep the link for
        # display/debugging but leave platform unset — not auto-joinable.
        return UpcomingEventLink(
            video_link=link, platform=None, native_meeting_id=None, passcode=passcode
        )

    platform, native_meeting_id = detected
    return UpcomingEventLink(
        video_link=link,
        platform=platform,
        native_meeting_id=native_meeting_id,
        passcode=passcode,
    )
