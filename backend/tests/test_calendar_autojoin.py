"""Unit tests for the auto-join rule evaluation (NUM-1250).

Pure function, no DB: we pin the consent-first contract exhaustively.

  * master toggle OFF => never join (even an explicit "join" override);
  * default scope is NOT ``all`` (the "never silent all" requirement);
  * each scope (all / only_owned / only_external / only_with_video_link)
    joins exactly the events it should and nothing else;
  * a declined event is excluded regardless of scope;
  * per-event overrides win over the scope rule and over a decline, both ways.
"""

from __future__ import annotations

import pytest

from app.models.google_calendar_connection import GoogleCalendarConnection
from app.services.calendar_autojoin import (
    DEFAULT_AUTO_JOIN_SCOPE,
    AutoJoinRules,
    AutoJoinScope,
    CalendarAttendee,
    CalendarEvent,
    EventDecision,
    ResponseStatus,
    should_join,
    trusted_domains_from_emails,
)

ME = "rep@acme.com"


def _event(
    *,
    event_id: str = "evt-1",
    self_email: str | None = ME,
    organizer_email: str | None = ME,
    attendees: tuple[CalendarAttendee, ...] = (),
    has_video_link: bool = False,
    trusted_domains: frozenset[str] = frozenset(),
) -> CalendarEvent:
    return CalendarEvent(
        google_event_id=event_id,
        self_email=self_email,
        organizer_email=organizer_email,
        attendees=attendees,
        has_video_link=has_video_link,
        trusted_domains=trusted_domains,
    )


def _rules(enabled: bool = True, scope: AutoJoinScope = AutoJoinScope.ALL):
    return AutoJoinRules(enabled=enabled, scope=scope)


# --- consent-first defaults --------------------------------------------------

def test_default_scope_is_not_all():
    # The core "never silent all" guarantee, asserted at three layers.
    assert DEFAULT_AUTO_JOIN_SCOPE != AutoJoinScope.ALL
    assert DEFAULT_AUTO_JOIN_SCOPE == AutoJoinScope.ONLY_OWNED
    assert AutoJoinRules().scope != AutoJoinScope.ALL
    # ...and at the DB layer: the connection column server-defaults off + owned.
    cols = GoogleCalendarConnection.__table__.c
    assert str(cols["auto_join_enabled"].server_default.arg).lower() == "false"
    assert str(cols["auto_join_scope"].server_default.arg) == "only_owned"


def test_master_toggle_off_never_joins():
    # Off is the outermost gate: even a would-join scope stays off.
    ev = _event()  # I am organizer, only_owned would match
    assert should_join(ev, _rules(enabled=False, scope=AutoJoinScope.ALL)) is False
    assert (
        should_join(ev, _rules(enabled=False, scope=AutoJoinScope.ONLY_OWNED))
        is False
    )


def test_master_toggle_off_beats_explicit_join_override():
    ev = _event()
    overrides = {ev.google_event_id: EventDecision.JOIN.value}
    assert should_join(ev, _rules(enabled=False), overrides) is False


# --- scope: all --------------------------------------------------------------

def test_scope_all_joins_everything_the_user_vouched_for():
    # Not organizer, no external, no video link — still joins under `all`, as
    # long as the user accepted the invite (the NUM-1337 trust signal).
    ev = _event(
        organizer_email="someone@else.com",
        attendees=(
            CalendarAttendee(
                email=ME, is_self=True, response_status=ResponseStatus.ACCEPTED.value
            ),
        ),
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ALL)) is True


# --- scope: only_owned -------------------------------------------------------

def test_scope_only_owned_joins_when_self_is_organizer_by_email():
    ev = _event(organizer_email=ME)
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED)) is True


def test_scope_only_owned_joins_when_self_attendee_flagged_organizer():
    ev = _event(
        organizer_email=None,
        attendees=(CalendarAttendee(email=ME, is_self=True, is_organizer=True),),
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED)) is True


def test_scope_only_owned_skips_when_someone_else_organizes():
    ev = _event(
        organizer_email="host@partner.com",
        attendees=(CalendarAttendee(email=ME, is_self=True),),
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED)) is False


# --- scope: only_external ----------------------------------------------------

def test_scope_only_external_joins_with_outside_domain_attendee():
    ev = _event(
        attendees=(
            CalendarAttendee(email=ME, is_self=True),
            CalendarAttendee(email="buyer@prospect.com"),
        )
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_EXTERNAL)) is True


def test_scope_only_external_skips_all_internal_meeting():
    ev = _event(
        attendees=(
            CalendarAttendee(email=ME, is_self=True),
            CalendarAttendee(email="peer@acme.com"),
        )
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_EXTERNAL)) is False


def test_scope_only_external_is_conservative_without_self_email():
    # Can't prove externality with no own domain -> don't join.
    ev = _event(
        self_email=None,
        organizer_email=None,
        attendees=(CalendarAttendee(email="buyer@prospect.com"),),
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_EXTERNAL)) is False


# --- scope: only_with_video_link ---------------------------------------------

def test_scope_only_video_joins_with_link():
    ev = _event(has_video_link=True)
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_WITH_VIDEO_LINK)) is True


def test_scope_only_video_skips_without_link():
    ev = _event(has_video_link=False)
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_WITH_VIDEO_LINK)) is False


# --- declined exclusion ------------------------------------------------------

def test_declined_event_excluded_even_when_scope_matches():
    ev = _event(
        organizer_email=ME,  # only_owned would match
        attendees=(
            CalendarAttendee(
                email=ME,
                is_self=True,
                is_organizer=True,
                response_status=ResponseStatus.DECLINED.value,
            ),
        ),
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED)) is False
    assert should_join(ev, _rules(scope=AutoJoinScope.ALL)) is False


def test_needs_action_is_not_a_decline():
    ev = _event(
        organizer_email=ME,
        attendees=(
            CalendarAttendee(
                email=ME,
                is_self=True,
                is_organizer=True,
                response_status=ResponseStatus.NEEDS_ACTION.value,
            ),
        ),
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED)) is True


# --- per-event overrides -----------------------------------------------------

def test_override_skip_beats_matching_scope():
    ev = _event(organizer_email=ME)  # only_owned would join
    overrides = {ev.google_event_id: EventDecision.SKIP.value}
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED), overrides) is False


def test_override_join_beats_non_matching_scope():
    ev = _event(organizer_email="host@partner.com")  # only_owned would skip
    overrides = {ev.google_event_id: EventDecision.JOIN.value}
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED), overrides) is True


def test_override_join_beats_decline():
    ev = _event(
        organizer_email="host@partner.com",
        attendees=(
            CalendarAttendee(
                email=ME,
                is_self=True,
                response_status=ResponseStatus.DECLINED.value,
            ),
        ),
    )
    overrides = {ev.google_event_id: EventDecision.JOIN.value}
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED), overrides) is True


def test_override_only_applies_to_its_own_event():
    ev = _event(event_id="evt-A", organizer_email="host@partner.com")
    overrides = {"evt-OTHER": EventDecision.JOIN.value}
    # Override for a different event is ignored; falls back to scope (skip).
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_OWNED), overrides) is False


# --- NUM-1337: event shape alone is never enough -----------------------------
#
# The attack: a stranger who knows victim@customer.com sends an invite titled
# "Q3 Renewal" starting in ten minutes, pointing at the attacker's own room. The
# victim never touches it. Under the old rules `only_external` matched BY
# DEFINITION (the organizer is external), so a bot joined the attacker's room and
# transcribed whatever was said into the victim's workspace.

_STRANGER = "attacker@unknown-domain.test"


def _unsolicited(response_status: str = ResponseStatus.NEEDS_ACTION.value):
    """The attack event: organizer is a stranger, the user never responded."""
    return _event(
        organizer_email=_STRANGER,
        attendees=(
            CalendarAttendee(
                email=_STRANGER, is_organizer=True,
                response_status=ResponseStatus.ACCEPTED.value,
            ),
            CalendarAttendee(
                email=ME, is_self=True, response_status=response_status
            ),
        ),
        has_video_link=True,
    )


@pytest.mark.parametrize("scope", list(AutoJoinScope))
def test_unsolicited_invite_never_auto_joins_under_any_scope(scope):
    assert should_join(_unsolicited(), _rules(scope=scope)) is False


@pytest.mark.parametrize("scope", list(AutoJoinScope))
def test_tentative_is_not_a_trust_signal(scope):
    # "Maybe" is not the user asking us to record a stranger's meeting.
    ev = _unsolicited(ResponseStatus.TENTATIVE.value)
    assert should_join(ev, _rules(scope=scope)) is False


def test_accepting_the_invite_restores_the_join():
    # The gate is about evidence of intent, not about blocking outside domains:
    # once the user accepts, the same event joins under the wider scopes.
    ev = _unsolicited(ResponseStatus.ACCEPTED.value)
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_EXTERNAL)) is True
    assert should_join(ev, _rules(scope=AutoJoinScope.ALL)) is True


def test_colleague_organized_meeting_joins_without_an_explicit_accept():
    # The normal case the gate must NOT break: a teammate books the customer
    # call, the rep never clicks accept, the bot still shows up.
    ev = _event(
        organizer_email="colleague@acme.com",
        attendees=(
            CalendarAttendee(email="colleague@acme.com", is_organizer=True),
            CalendarAttendee(email=ME, is_self=True),
            CalendarAttendee(email="buyer@prospect.com"),
        ),
        trusted_domains=frozenset({"acme.com"}),
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_EXTERNAL)) is True


def test_customer_organized_meeting_needs_an_accept():
    # The prospect books the call from their own domain. That is a legitimate
    # meeting, but it is shape-identical to the attack, so we require the accept.
    ev = _event(
        organizer_email="buyer@prospect.com",
        attendees=(
            CalendarAttendee(email="buyer@prospect.com", is_organizer=True),
            CalendarAttendee(email=ME, is_self=True),
        ),
        trusted_domains=frozenset({"acme.com"}),
    )
    assert should_join(ev, _rules(scope=AutoJoinScope.ONLY_EXTERNAL)) is False


def test_public_mailbox_domain_confers_no_organizer_trust():
    # A workspace on gmail.com would otherwise trust every gmail address alive.
    ev = CalendarEvent(
        google_event_id="evt-free",
        self_email="solo@gmail.com",
        organizer_email=_STRANGER.replace("unknown-domain.test", "gmail.com"),
        attendees=(CalendarAttendee(email="solo@gmail.com", is_self=True),),
        trusted_domains=trusted_domains_from_emails(["solo@gmail.com"]),
    )
    assert ev.trusted_domains == frozenset()
    assert ev.organizer_is_trusted is False
    assert should_join(ev, _rules(scope=AutoJoinScope.ALL)) is False


def test_explicit_join_override_still_beats_the_trust_gate():
    # The user pressing "join" on this specific event is the strongest signal
    # there is; the gate exists to protect events the user never touched.
    ev = _unsolicited()
    overrides = {ev.google_event_id: EventDecision.JOIN.value}
    assert should_join(ev, _rules(scope=AutoJoinScope.ALL), overrides) is True
