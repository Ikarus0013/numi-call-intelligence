"""Auto-join rule evaluation (NUM-1250, calendar auto-join — NUM-1245 parent).

The pure decision layer that answers a single question for one calendar event:
*should Numi dispatch a bot to auto-join this meeting?* It sits between the
Google Calendar sync (NUM-1249) and the dispatcher (NUM-1251), and it is
deliberately **pure** — no DB, no I/O, no clock — so every rule scope and the
declined-event exclusion are exhaustively unit-testable.

Consent-first contract (the whole reason this issue exists):

* The master toggle (:attr:`AutoJoinRules.enabled`) is the outermost gate. It is
  **OFF after connect** (see the ``google_calendar_connections.auto_join_enabled``
  server default) and while it is off nothing auto-joins — not even an event the
  user explicitly marked "join". Connecting a calendar never silently arms
  auto-join.
* There is **no silent ``all`` default**. The default scope is
  :data:`DEFAULT_AUTO_JOIN_SCOPE` (``only_owned``); ``all`` is only ever reached
  when a user deliberately widens the scope.

* Event *shape* is never sufficient on its own. Anyone who knows a user's email
  address can put an event on their calendar, so ``only_external`` is satisfied
  by definition by a stranger inviting from an outside domain. Before any scope
  rule runs, the event must carry a **trust signal** — see
  :func:`has_trust_signal` (NUM-1337).

Precedence, outermost first:

1. master toggle OFF                          -> never join
2. explicit per-event override (join / skip)  -> honour it verbatim
3. the user declined the event                -> never join
4. no trust signal on the event               -> never join
5. the rule scope                             -> all / owned / external / video
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping


class AutoJoinScope(str, Enum):
    """Which events the master toggle, once on, actually joins."""

    #: Every event. Never a silent default — only when the user opts into it.
    ALL = "all"
    #: Events with at least one attendee outside the user's own email domain.
    ONLY_EXTERNAL = "only_external"
    #: Events the user organizes.
    ONLY_OWNED = "only_owned"
    #: Events that carry a video-conference link.
    ONLY_WITH_VIDEO_LINK = "only_with_video_link"


#: The scope a freshly connected calendar gets. Intentionally NOT ``ALL`` — the
#: "never silent all" requirement of NUM-1250. Owned-only is the narrowest
#: scope that is still useful out of the box (your own meetings, no surprises on
#: meetings other people run).
DEFAULT_AUTO_JOIN_SCOPE = AutoJoinScope.ONLY_OWNED


class EventDecision(str, Enum):
    """An explicit per-event override the user set, overriding the scope rule."""

    JOIN = "join"
    SKIP = "skip"


class ResponseStatus(str, Enum):
    """Google's ``attendee.responseStatus`` values we care about."""

    NEEDS_ACTION = "needsAction"
    DECLINED = "declined"
    TENTATIVE = "tentative"
    ACCEPTED = "accepted"


def _domain(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    return email.rsplit("@", 1)[1].lower()


#: Consumer mailbox providers. A workspace whose members are all on gmail.com
#: gets no signal from "the organizer shares a member's domain" — anyone can
#: register a gmail address — so those domains never confer organizer trust and
#: such a workspace falls back to needing an explicit ``accepted`` (NUM-1337).
PUBLIC_EMAIL_DOMAINS = frozenset(
    {
        "aol.com",
        "fastmail.com",
        "gmail.com",
        "gmx.at",
        "gmx.ch",
        "gmx.de",
        "gmx.net",
        "googlemail.com",
        "hey.com",
        "hotmail.com",
        "icloud.com",
        "live.com",
        "mail.com",
        "me.com",
        "msn.com",
        "outlook.com",
        "posteo.de",
        "proton.me",
        "protonmail.com",
        "t-online.de",
        "web.de",
        "yahoo.com",
        "yahoo.de",
        "yandex.com",
        "zoho.com",
    }
)


def trusted_domains_from_emails(emails) -> frozenset[str]:
    """The set of workspace-member email domains that may confer organizer trust.

    Public mailbox providers are dropped (see :data:`PUBLIC_EMAIL_DOMAINS`) —
    keeping them would make the trust gate a no-op for any workspace on a
    consumer domain.
    """
    out = set()
    for email in emails:
        dom = _domain(email)
        if dom and dom not in PUBLIC_EMAIL_DOMAINS:
            out.add(dom)
    return frozenset(out)


@dataclass(frozen=True)
class CalendarAttendee:
    """One attendee on an event, normalized from Google's ``attendees[]``."""

    email: str
    #: True for the row that represents the connected user (Google's ``self``).
    is_self: bool = False
    #: True when this attendee is the event organizer.
    is_organizer: bool = False
    #: Google ``responseStatus``: needsAction / declined / tentative / accepted.
    response_status: str | None = None


@dataclass(frozen=True)
class CalendarEvent:
    """A normalized calendar event — only the fields the rules read.

    Built from a Google Calendar event by the sync/adapter layer; the evaluation
    below never touches the raw Google payload, which keeps it pure and testable.
    """

    google_event_id: str
    #: The connected user's own email, used to resolve "external" and "owned".
    self_email: str | None = None
    organizer_email: str | None = None
    attendees: tuple[CalendarAttendee, ...] = field(default_factory=tuple)
    #: True when the event has a hangoutLink / conferenceData video entry point.
    has_video_link: bool = False
    #: Email domains that count as "ours" for organizer trust — every workspace
    #: member's domain, minus the public mailbox providers. Supplied by the
    #: caller so this layer stays pure; empty means "no domain confers trust".
    trusted_domains: frozenset[str] = frozenset()

    def _self_attendee(self) -> CalendarAttendee | None:
        self_dom = self.self_email.lower() if self.self_email else None
        for a in self.attendees:
            if a.is_self or (self_dom and a.email.lower() == self_dom):
                return a
        return None

    @property
    def self_declined(self) -> bool:
        """True iff the connected user declined this event.

        We only exclude on an *explicit* decline. needsAction / tentative /
        unknown are not declines and stay eligible for the scope rules.
        """
        me = self._self_attendee()
        return bool(me and me.response_status == ResponseStatus.DECLINED.value)

    @property
    def is_self_organizer(self) -> bool:
        """True iff the connected user organizes this event."""
        me = self._self_attendee()
        if me and me.is_organizer:
            return True
        return bool(
            self.self_email
            and self.organizer_email
            and self.organizer_email.lower() == self.self_email.lower()
        )

    @property
    def self_accepted(self) -> bool:
        """True iff the connected user explicitly accepted this event.

        ``needsAction`` is an invite the user has never opened, and ``tentative``
        is not a commitment — neither counts. Only an accept is an affirmative
        act by the user.
        """
        me = self._self_attendee()
        return bool(me and me.response_status == ResponseStatus.ACCEPTED.value)

    @property
    def organizer_is_trusted(self) -> bool:
        """True iff the organizer's email domain is one of the workspace's own.

        Conservative when either side is unknown: an organizer we cannot resolve
        to a domain is not trusted.
        """
        organizer = _domain(self.organizer_email)
        if organizer is None:
            return False
        own = _domain(self.self_email)
        if own is not None and organizer == own and own not in PUBLIC_EMAIL_DOMAINS:
            return True
        return organizer in self.trusted_domains

    @property
    def has_external_attendee(self) -> bool:
        """True iff any attendee is outside the user's own email domain.

        Conservative when the user's own domain is unknown (no ``self_email``):
        we cannot prove externality, so we report False rather than join.
        """
        own = _domain(self.self_email)
        if own is None:
            return False
        return any(_domain(a.email) not in (None, own) for a in self.attendees)


@dataclass(frozen=True)
class AutoJoinRules:
    """The per-connection rule config the master toggle + scope encode."""

    #: Master toggle. OFF after connect; while off, nothing auto-joins.
    enabled: bool = False
    scope: AutoJoinScope = DEFAULT_AUTO_JOIN_SCOPE


def has_trust_signal(event: CalendarEvent) -> bool:
    """Is there any evidence this event is one the user actually wanted (NUM-1337)?

    A calendar invite is unauthenticated attacker-controlled input: knowing an
    address is enough to put an event on someone's calendar. Every scope except
    ``only_owned`` matches on event *shape*, and shape is exactly what an
    attacker controls — ``only_external`` in particular is satisfied by
    definition by a stranger inviting from an outside domain.

    So we require one of three affirmative signals before any scope rule runs:

    * the user organizes the event;
    * the organizer is on a domain the workspace owns;
    * the user explicitly accepted the invite.

    ``only_owned`` satisfies the first by construction, so this gate narrows
    nothing there. For the wider scopes the cost is real and intended: an
    unsolicited invite the user never opened no longer sends a bot.
    """
    return (
        event.is_self_organizer or event.organizer_is_trusted or event.self_accepted
    )


def _matches_scope(event: CalendarEvent, scope: AutoJoinScope) -> bool:
    if scope == AutoJoinScope.ALL:
        return True
    if scope == AutoJoinScope.ONLY_OWNED:
        return event.is_self_organizer
    if scope == AutoJoinScope.ONLY_EXTERNAL:
        return event.has_external_attendee
    if scope == AutoJoinScope.ONLY_WITH_VIDEO_LINK:
        return event.has_video_link
    return False


def should_join(
    event: CalendarEvent,
    rules: AutoJoinRules,
    overrides: Mapping[str, str] | None = None,
) -> bool:
    """Decide whether to auto-join ``event`` under ``rules`` and ``overrides``.

    ``overrides`` maps ``google_event_id`` -> :class:`EventDecision` value
    (``"join"`` / ``"skip"``); it is the materialized set of
    ``calendar_event_decision`` rows for the connection. Pure and total — same
    inputs always yield the same bool, no side effects.

    Precedence (outermost wins): master toggle -> per-event override ->
    declined-event exclusion -> trust gate -> scope rule.
    """
    # 1. Master toggle is the top-level consent gate. Off => never, full stop.
    if not rules.enabled:
        return False

    # 2. An explicit per-event decision is the user's direct intent for this
    #    event and overrides the scope rule (and a decline) in either direction.
    if overrides:
        decision = overrides.get(event.google_event_id)
        if decision == EventDecision.JOIN.value:
            return True
        if decision == EventDecision.SKIP.value:
            return False

    # 3. A declined event is never auto-joined regardless of scope.
    if event.self_declined:
        return False

    # 4. An event nobody vouched for is never auto-joined, whatever its shape.
    #    ONLY_OWNED passes this by construction (self-organizer), so the gate
    #    only narrows the wider scopes — which is the point.
    if not has_trust_signal(event):
        return False

    # 5. Fall back to the configured scope.
    return _matches_scope(event, rules.scope)
