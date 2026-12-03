"""Rubric templates + items for coaching v2 scoring (NUM-431 / NUM-430).

The v2 scorer is a checklist rater: every item is an observable
yes/no/partial question whose answer must cite an event from the Phase 1
timeline. The numeric score is a pure function of the checklist — the LLM
never picks a number.

NUM-431 layers a `RubricTemplate` (motion) on top of the per-item
`applies_to_call_types` filter. Each workspace selects a default template
at onboarding; calls may override per-row. Templates and their items are
defined in code (not DB) so changes ship with the rest of the rater
prompt and stay in version control. The workspace row only stores the
template id.

The four starter templates cover the ICPs we currently sell into:

- `saas_outbound` — outbound SaaS sales call
- `agency_discovery` — first call from a digital/services agency
- `recruiting_outbound` — recruiter cold call to a passive candidate
- `generic_discovery` — vendor-agnostic fallback (the default)

`select_rubric(template_id, call_type)` returns the items that should
run for a given (template, call_type) pair: pick the template, then
filter its items by call_type. Items default to applying across every
call type so the template-id is the dominant axis.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# The legacy `coaching_results` numeric columns we backfill from rubrics.
Dimension = Literal[
    "overall",
    "discovery",
    "objection_handling",
    "bant_coverage",
    "demo_engagement",
]

CallType = Literal["cold_call", "discovery", "demo", "follow_up", "closing", "other"]

_ALL_CALL_TYPES: tuple[CallType, ...] = (
    "cold_call",
    "discovery",
    "demo",
    "follow_up",
    "closing",
)


@dataclass(frozen=True)
class RubricItem:
    """A single observable checklist question.

    `id` is the stable handle that rubric output rows are keyed by, so do
    not rename existing ids without a migration. `description` is the
    question shown to the rater — phrase it so the only honest answers are
    yes / no / partial / n/a.

    `weight` defaults to 1; bump to 2 for load-bearing items, 3 for the
    single most diagnostic item per template. The rater never sees the
    raw weight as a score input — it only affects aggregation.

    `applies_to_call_types` lets one template cover multiple call_types
    (e.g. cold_call + follow_up). Starter-template items default to every
    call_type so the template_id is the dominant selection axis; per-call
    overrides happen at the call row, not here.

    `good_example` / `bad_example` are inlined in the rater prompt to anchor
    "what passes" without shipping per-template demo transcripts. They are
    not consumed by the scoring code.
    """

    id: str
    description: str
    dimension: Dimension
    weight: float = 1.0
    applies_to_call_types: tuple[CallType, ...] = _ALL_CALL_TYPES
    good_example: str | None = None
    bad_example: str | None = None


@dataclass(frozen=True)
class RubricTemplate:
    """A motion-specific bundle of rubric items + an orientation prompt.

    `description` is the motion-specific preamble we inject at the top of
    the rater system prompt (after the static base preamble). It tells
    the rater what kind of conversation it is rating and what the rep's
    job is on this call. Keep it to 2–3 sentences so the prompt stays
    cheap.

    `items` are the checklist questions that run when this template is
    selected; they are filtered by call_type at runtime in
    `select_rubric`.
    """

    id: str
    motion: str
    name: str
    description: str
    items: tuple[RubricItem, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Shared items — referenced by multiple templates
# ---------------------------------------------------------------------------
# Defining shared items once keeps a single canonical definition (including
# weight + good/bad) so the same item id never has two divergent shapes.

_OBJECTION_ACK = RubricItem(
    id="objection_acknowledged_before_answered",
    description=(
        "When the prospect raised an objection or pushback, did the rep "
        "verbally acknowledge or validate it BEFORE moving to a response? "
        "Cite the objection event(s) from the timeline."
    ),
    dimension="objection_handling",
    weight=2.0,
    good_example=(
        "Prospect: 'Wir haben kein Budget für dieses Jahr.' "
        "Rep: 'Verstehe, kein Budget ist ein Showstopper — kann ich kurz "
        "fragen, wann das Budget für nächstes Jahr geplant wird?'"
    ),
    bad_example=(
        "Prospect: 'Wir haben kein Budget für dieses Jahr.' "
        "Rep: 'Aber wir haben ROI in 60 Tagen!'"
    ),
)

_CLEAR_NEXT_STEP = RubricItem(
    id="clear_next_step_proposed",
    description=(
        "Did the rep propose a specific, concrete next step (named action "
        "+ owner OR date) before the call ended? Cite the relevant "
        "commitment event(s)."
    ),
    dimension="overall",
    weight=2.0,
    good_example="'Könnten wir Donnerstag 14 Uhr oder Freitag 10 Uhr für 20 Min einplanen?'",
    bad_example="'Super, ich melde mich demnächst per E-Mail.'",
)


# ---------------------------------------------------------------------------
# Template 1 — SaaS outbound
# ---------------------------------------------------------------------------

_SAAS_OUTBOUND_DESCRIPTION = (
    "You are scoring an outbound sales call where a SaaS rep is calling a "
    "target buyer for the first time. The rep's job is to earn 20-30 "
    "seconds, validate fit, and book a next meeting — not to demo or "
    "close. Reward concise relevance and prospect-centric questions; "
    "penalize feature-dumps and vague next steps."
)

_SAAS_OUTBOUND_ITEMS: tuple[RubricItem, ...] = (
    RubricItem(
        id="intro_name_company_and_reason",
        description=(
            "In the opening of the call, did the rep clearly state their own "
            "name, the company they are calling from, AND a one-sentence "
            "reason for the call? Cite the intro turn."
        ),
        dimension="overall",
        weight=2.0,
        good_example=(
            "'Hi Sarah, this is Ron from Numi — I'm calling because I saw "
            "your team just rolled out HubSpot Sales Hub and we help RevOps "
            "leaders score every call against their playbook automatically.'"
        ),
        bad_example="'Hi, do you have a minute to talk about a sales tool?'",
    ),
    RubricItem(
        id="permission_or_pattern_interrupt",
        description=(
            "Did the rep ask permission to continue OR use a clean pattern "
            "interrupt before pitching (e.g. 'haben Sie kurz 30 Sekunden?' "
            "or naming the unusual reason for the call)? Cite the question "
            "or pattern-interrupt event."
        ),
        dimension="overall",
        weight=1.0,
        good_example="'Ich weiß, ich rufe Sie kalt an — haben Sie 30 Sekunden für den Grund meines Anrufs?'",
        bad_example="Rep launches into pitch without checking timing or framing the call.",
    ),
    RubricItem(
        id="tied_to_trigger_or_role",
        description=(
            "Within roughly the first 30 seconds, did the rep tie the call "
            "to the prospect's specific role, stack, recent news, or a "
            "named trigger — instead of a generic pitch? Cite the relevant "
            "rep turn."
        ),
        dimension="overall",
        weight=2.0,
        good_example=(
            "'Ich rufe an, weil Ihr Team gerade auf HubSpot umgestiegen ist "
            "und RevOps-Leiter in dieser Phase typischerweise X-Problem haben.'"
        ),
        bad_example="'Wir helfen Vertriebsteams dabei, mehr Deals zu schließen.'",
    ),
    RubricItem(
        id="asked_open_question_before_pitch",
        description=(
            "Before launching into a product pitch, did the rep ask at least "
            "one open question to understand the prospect's context? Cite "
            "the question event."
        ),
        dimension="discovery",
        weight=2.0,
        good_example="'Wie scoren Sie heute Ihre Cold Calls — manuell oder automatisiert?'",
        bad_example="Rep pitches features for 90 seconds before any question.",
    ),
    RubricItem(
        id="value_prop_specific_not_feature_dump",
        description=(
            "When pitching, did the rep tie the value proposition to the "
            "prospect's role, stack, or segment — instead of a feature-list "
            "dump? Cite the claim event(s)."
        ),
        dimension="overall",
        weight=2.0,
        good_example=(
            "'Für RevOps-Leiter mit HubSpot bedeutet das: jedes Coaching "
            "läuft automatisch, ohne dass Sie 10 Minuten pro Call reviewen.'"
        ),
        bad_example="Rep lists every feature without anchoring to the prospect's situation.",
    ),
    _OBJECTION_ACK,
    RubricItem(
        id="booked_specific_next_meeting",
        description=(
            "Did the rep convert the call into a concrete next meeting "
            "(named slot, or 'I'll send 2 options today') instead of a "
            "vague 'I'll follow up'? Cite the commitment event."
        ),
        dimension="overall",
        weight=2.0,
        good_example="'Könnten wir 20 Minuten Donnerstag 14 Uhr oder Freitag 10 Uhr einplanen?'",
        bad_example="'Super, ich melde mich nächste Woche per E-Mail.'",
    ),
)

SAAS_OUTBOUND = RubricTemplate(
    id="saas_outbound",
    motion="saas_outbound",
    name="SaaS outbound",
    description=_SAAS_OUTBOUND_DESCRIPTION,
    items=_SAAS_OUTBOUND_ITEMS,
)


# ---------------------------------------------------------------------------
# Template 2 — Agency discovery
# ---------------------------------------------------------------------------

_AGENCY_DISCOVERY_DESCRIPTION = (
    "You are scoring a first discovery call between a services/agency rep "
    "and a prospective client. The rep's job is to qualify fit, surface "
    "the underlying business problem (not just the requested deliverable), "
    "understand budget envelope, and identify the actual decision maker. "
    "Reward depth over breadth; penalize jumping to scope/SOW before the "
    "problem is understood."
)

_AGENCY_DISCOVERY_ITEMS: tuple[RubricItem, ...] = (
    RubricItem(
        id="surfaced_business_outcome_not_just_deliverable",
        description=(
            "Did the rep get past 'we want a redesign / new campaign' to "
            "the underlying business outcome (revenue, retention, hiring)? "
            "Cite the question and the client answer event."
        ),
        dimension="discovery",
        weight=3.0,
        good_example=(
            "Client: 'We need a new website.' Rep: 'Got it — what would the "
            "new site need to do for the business that the current one "
            "doesn't? Is this about lead volume, brand, something else?'"
        ),
        bad_example=(
            "Client: 'We need a new website.' Rep: 'Great, we do that — "
            "what pages do you need?'"
        ),
    ),
    RubricItem(
        id="asked_3_plus_open_questions",
        description=(
            "Did the rep ask at least 3 distinct OPEN-ended questions to "
            "the client (question_type='open' in the timeline)? Cite each."
        ),
        dimension="discovery",
        weight=2.0,
        good_example="Rep asks 'Was treibt dieses Projekt?', 'Wie messen Sie Erfolg?', 'Was würde Sie davon abhalten?'",
        bad_example="Rep asks only closed/yes-no questions throughout the call.",
    ),
    RubricItem(
        id="pain_in_clients_words",
        description=(
            "Was a pain or frustration captured in the CLIENT'S own "
            "phrasing (not paraphrased by the rep)? Cite the pain_point "
            "event."
        ),
        dimension="discovery",
        weight=2.0,
        good_example=(
            "Client: 'Unsere Marketing-Pipeline ist tot, wir bekommen "
            "weniger als 5 qualifizierte Leads pro Monat.'"
        ),
        bad_example="Rep summarises pain but the client never verbalises it directly.",
    ),
    RubricItem(
        id="identified_decision_maker_and_influencers",
        description=(
            "Did the rep ask who else signs off AND who else is involved "
            "day-to-day on the engagement? Cite the relevant stakeholder "
            "questions or mentions."
        ),
        dimension="bant_coverage",
        weight=2.0,
        good_example="'Wer würde das final freigeben — und wer ist im Tagesgeschäft involviert?'",
        bad_example="Rep never asks about other stakeholders; assumes the speaker decides alone.",
    ),
    RubricItem(
        id="budget_envelope_surfaced",
        description=(
            "Did the rep surface a budget range, prior-spend reference, or "
            "an explicit 'no number yet' with a process? Cite the relevant "
            "pricing_mention or question."
        ),
        dimension="bant_coverage",
        weight=2.0,
        good_example="'Haben Sie ein grobes Budget im Kopf, oder wäre das im Q3-Cycle zu klären?'",
        bad_example="Rep finishes the call without ever raising budget.",
    ),
    RubricItem(
        id="timeline_and_trigger_surfaced",
        description=(
            "Did the rep surface WHEN the work needs to land AND WHAT is "
            "driving that date? Cite the question or stated trigger."
        ),
        dimension="bant_coverage",
        weight=1.0,
        good_example="'Bis wann muss das live sein — und was passiert, wenn es später kommt?'",
        bad_example="Rep gets a date but never asks why; treats it as an arbitrary deadline.",
    ),
    RubricItem(
        id="did_not_pitch_scope_prematurely",
        description=(
            "Did the rep AVOID jumping into a proposed scope/SOW before "
            "the problem AND stakeholders were understood? If they pitched "
            "scope in the first 5-10 minutes, mark no. Cite the claim "
            "event(s) that did or did not propose scope early."
        ),
        dimension="overall",
        weight=2.0,
        good_example="Rep waits until ~min 25 of a 30-min call before proposing structure.",
        bad_example="Rep proposes a 3-phase engagement in the first 5 minutes.",
    ),
    _CLEAR_NEXT_STEP,
)

AGENCY_DISCOVERY = RubricTemplate(
    id="agency_discovery",
    motion="agency_discovery",
    name="Agency discovery",
    description=_AGENCY_DISCOVERY_DESCRIPTION,
    items=_AGENCY_DISCOVERY_ITEMS,
)


# ---------------------------------------------------------------------------
# Template 3 — Recruiting outbound
# ---------------------------------------------------------------------------

_RECRUITING_OUTBOUND_DESCRIPTION = (
    "You are scoring an outbound call from a recruiter to a passive "
    "candidate. The recruiter's job is to earn permission, personalize "
    "relevance, understand career motivations, qualify on must-haves "
    "(comp range, location/remote, notice period), and secure a next "
    "conversation — without overselling the role on call one."
)

_RECRUITING_OUTBOUND_ITEMS: tuple[RubricItem, ...] = (
    RubricItem(
        id="intro_named_role_and_company",
        description=(
            "Within the first 30 seconds, did the recruiter state their own "
            "name, name the hiring company (or 'confidential client' with a "
            "reason), AND name the role? Cite the intro turn."
        ),
        dimension="overall",
        weight=2.0,
        good_example=(
            "'Hi, hier ist Lisa von Acme Recruiting — ich rufe für eine "
            "Senior-Backend-Rolle bei einem Series-B SaaS in Berlin an.'"
        ),
        bad_example="'Hi, ich habe eine spannende Gelegenheit für Sie.'",
    ),
    RubricItem(
        id="permission_to_continue_asked",
        description=(
            "Did the recruiter explicitly ask whether it is a good time / "
            "'haben Sie kurz 2 Minuten?' before pitching the role? Cite the "
            "question event."
        ),
        dimension="overall",
        weight=1.0,
        good_example="'Haben Sie 2 Minuten, dass ich Ihnen kurz den Kontext gebe?'",
        bad_example="Recruiter launches into job pitch without checking timing.",
    ),
    RubricItem(
        id="personalized_to_candidate_background",
        description=(
            "Did the recruiter reference something specific from the "
            "candidate's background (current company, project, tenure, "
            "skill) — not generic flattery? Cite the rep turn."
        ),
        dimension="overall",
        weight=2.0,
        good_example=(
            "'Ich habe gesehen, Sie haben letztes Jahr die Migration von "
            "Mongo bei Acme geleitet — genau das ist der Hintergrund für "
            "diese Rolle.'"
        ),
        bad_example="'Ich bin auf Ihr Profil gestoßen und war sehr beeindruckt.'",
    ),
    RubricItem(
        id="asked_about_career_motivations",
        description=(
            "Did the recruiter ask an open question about what the "
            "candidate is looking for, or what would have to be true to "
            "move? Cite the question."
        ),
        dimension="discovery",
        weight=2.0,
        good_example="'Was müsste in einer neuen Rolle drinstecken, damit es für Sie überhaupt interessant wäre?'",
        bad_example="Recruiter never asks about motivations; just pitches the role.",
    ),
    RubricItem(
        id="qualified_comp_range",
        description=(
            "Did the recruiter surface the candidate's comp expectation OR "
            "current comp range — or explicitly defer with a stated reason? "
            "Cite the question or pricing_mention."
        ),
        dimension="bant_coverage",
        weight=2.0,
        good_example=(
            "'Bevor wir tiefer gehen — gibt es eine Gehaltsspanne, in der "
            "ein Wechsel überhaupt Sinn ergibt?'"
        ),
        bad_example="Recruiter never raises comp at all on call one.",
    ),
    RubricItem(
        id="qualified_location_or_remote",
        description=(
            "Did the recruiter confirm location, remote policy, or "
            "relocation fit relative to the role? Cite the question."
        ),
        dimension="bant_coverage",
        weight=1.0,
        good_example="'Die Rolle ist hybrid Berlin — wäre 2 Tage Office machbar, oder eher full-remote?'",
        bad_example="Recruiter discusses the role for 15 minutes without confirming location fit.",
    ),
    RubricItem(
        id="qualified_notice_or_timing",
        description=(
            "Did the recruiter surface the candidate's notice period, "
            "earliest start, or active-search status? Cite the question."
        ),
        dimension="bant_coverage",
        weight=1.0,
        good_example="'Wie sieht Ihre Kündigungsfrist aus, falls etwas Spannendes passiert?'",
        bad_example="Recruiter never confirms timing; assumes candidate can start anytime.",
    ),
    RubricItem(
        id="did_not_oversell_role",
        description=(
            "Did the recruiter AVOID pitching the role end-to-end without "
            "first hearing what the candidate wants? If the recruiter "
            "monologued the role description for 3+ minutes upfront, mark "
            "no. Cite the rep turn."
        ),
        dimension="overall",
        weight=2.0,
        good_example="Recruiter gives 2 sentences on the role, then asks what would matter to the candidate.",
        bad_example="Recruiter pitches the role end-to-end for 4 minutes before any candidate question.",
    ),
    RubricItem(
        id="booked_specific_next_step",
        description=(
            "Did the recruiter propose a concrete next step — intro to "
            "hiring manager, formal interview slot, or 'I'll send the JD + "
            "2 times today'? Cite the commitment event."
        ),
        dimension="overall",
        weight=2.0,
        good_example="'Ich schicke Ihnen die JD plus 2 Slots für ein 30-Min mit dem CTO heute.'",
        bad_example="'Super, ich melde mich, sobald ich mehr weiß.'",
    ),
)

RECRUITING_OUTBOUND = RubricTemplate(
    id="recruiting_outbound",
    motion="recruiting_outbound",
    name="Recruiting outbound",
    description=_RECRUITING_OUTBOUND_DESCRIPTION,
    items=_RECRUITING_OUTBOUND_ITEMS,
)


# ---------------------------------------------------------------------------
# Template 4 — Generic discovery (default fallback)
# ---------------------------------------------------------------------------

_GENERIC_DISCOVERY_DESCRIPTION = (
    "You are scoring a sales/discovery call where the motion is not yet "
    "known. Score on universal sales fundamentals: did the rep open well, "
    "ask good questions, listen, handle pushback, and propose a real "
    "next step? Be conservative — only count what is clearly evidenced "
    "in the timeline."
)

_GENERIC_DISCOVERY_ITEMS: tuple[RubricItem, ...] = (
    RubricItem(
        id="intro_clear_and_purposeful",
        description=(
            "Did the rep introduce themselves with name, company, AND a "
            "reason for the call? Cite the intro turn."
        ),
        dimension="overall",
        weight=1.0,
        good_example="'Hi, Ron von Numi — ich rufe an wegen X.'",
        bad_example="'Hi, kurze Frage…' with no introduction at all.",
    ),
    RubricItem(
        id="asked_2_plus_open_questions",
        description=(
            "Did the rep ask at least 2 distinct OPEN-ended questions to "
            "the prospect? Cite each question event."
        ),
        dimension="discovery",
        weight=2.0,
        good_example="Rep asks 'Wie läuft das heute bei Ihnen?' and 'Was treibt das gerade?'",
        bad_example="Rep asks only closed/yes-no questions or none at all.",
    ),
    RubricItem(
        id="pain_or_goal_surfaced",
        description=(
            "Was at least one prospect pain, goal, or current-state "
            "problem captured? Cite the pain_point or goal event."
        ),
        dimension="discovery",
        weight=2.0,
        good_example="'Wir verlieren ~30% unserer Leads in der ersten Woche.'",
        bad_example="Rep never gets the prospect to articulate a pain or goal.",
    ),
    RubricItem(
        id="paraphrased_or_summarised",
        description=(
            "Did the rep paraphrase or summarise back a prospect answer "
            "at least once to confirm understanding? Cite the rep turn."
        ),
        dimension="discovery",
        weight=1.0,
        good_example=(
            "Prospect: 'Wir ertrinken in Inbound und unsere SDRs kommen "
            "nicht hinterher.' Rep: 'Also wenn ich Sie richtig verstehe, "
            "ist der Bottleneck Reaktionszeit, nicht Lead-Volumen — ist das "
            "fair?'"
        ),
        bad_example="Rep moves to next question without acknowledging the prior answer.",
    ),
    RubricItem(
        id="talk_listen_balance_reasonable",
        description=(
            "Did the prospect contribute substantive turns (beyond yes/no), "
            "and did the rep avoid monologuing? Use the timeline question/"
            "answer pairs as evidence; if the prospect never gave a "
            "substantive answer, mark 'no'."
        ),
        dimension="overall",
        weight=1.0,
        good_example="Prospect gives multi-sentence answers throughout; rep listens before responding.",
        bad_example="Rep monologues for 5+ minutes; prospect answers only with 'mhm' / 'ok'.",
    ),
    _OBJECTION_ACK,
    _CLEAR_NEXT_STEP,
)

GENERIC_DISCOVERY = RubricTemplate(
    id="generic_discovery",
    motion="generic_discovery",
    name="Generic discovery",
    description=_GENERIC_DISCOVERY_DESCRIPTION,
    items=_GENERIC_DISCOVERY_ITEMS,
)


# ---------------------------------------------------------------------------
# Public registry
# ---------------------------------------------------------------------------

STARTER_TEMPLATES: dict[str, RubricTemplate] = {
    t.id: t
    for t in (
        SAAS_OUTBOUND,
        AGENCY_DISCOVERY,
        RECRUITING_OUTBOUND,
        GENERIC_DISCOVERY,
    )
}

# `generic_discovery` is the fallback for unknown / unset template ids.
DEFAULT_TEMPLATE_ID = "generic_discovery"

# Plugin registries — populated by packs.py at import time (no circular import:
# packs.py imports from rubrics.py, not the reverse). Methodology packs and
# bring-your-own-rubric custom packs register here so get_template() and
# item_by_id() resolve them without any changes to the tribunal engine.
_EXTRA_TEMPLATES: dict[str, RubricTemplate] = {}
_EXTRA_ITEMS: dict[str, RubricItem] = {}


def register_template(template: RubricTemplate) -> None:
    """Register an additional template (e.g. a methodology pack) by id."""
    _EXTRA_TEMPLATES[template.id] = template


def register_item(item: RubricItem) -> None:
    """Register an additional rubric item (e.g. from a methodology pack)."""
    _EXTRA_ITEMS[item.id] = item


def get_template(template_id: str | None) -> RubricTemplate:
    """Resolve a template id to its `RubricTemplate`.

    Looks in STARTER_TEMPLATES first, then the plugin registry populated by
    methodology packs. Unknown / null ids fall back to `generic_discovery`.
    """
    if template_id:
        if template_id in STARTER_TEMPLATES:
            return STARTER_TEMPLATES[template_id]
        if template_id in _EXTRA_TEMPLATES:
            return _EXTRA_TEMPLATES[template_id]
    return STARTER_TEMPLATES[DEFAULT_TEMPLATE_ID]


def list_templates() -> list[RubricTemplate]:
    """Return all starter templates in a stable, UI-friendly order."""
    return [STARTER_TEMPLATES[tid] for tid in STARTER_TEMPLATES]


# All items across every template, deduplicated by id. Used by
# `item_by_id` so the post-rater sanitizer can rehydrate items the LLM
# emitted regardless of which template they came from.
ALL_ITEMS: tuple[RubricItem, ...] = tuple(
    {item.id: item for tpl in STARTER_TEMPLATES.values() for item in tpl.items}.values()
)


def select_rubric(
    template_id: str | None,
    call_type: str | None,
) -> tuple[RubricItem, ...]:
    """Return the rubric items that should run for `(template_id, call_type)`.

    Resolves the template (falling back to `generic_discovery` if the id is
    unknown), then filters the template's items by call_type. Items that
    apply to every call_type (the default) are always included; items
    scoped to specific call_types are dropped when the call_type doesn't
    match.

    Unknown / null / "other" call_types fall back to `discovery` for the
    filter — it is the most generic call_type and lines up with the
    default fallback template.
    """
    template = get_template(template_id)
    ct = (call_type or "").lower() or "discovery"
    if ct == "other" or ct not in {"cold_call", "discovery", "demo", "follow_up", "closing"}:
        ct = "discovery"
    return tuple(item for item in template.items if ct in item.applies_to_call_types)


def item_by_id(item_id: str) -> RubricItem | None:
    for item in ALL_ITEMS:
        if item.id == item_id:
            return item
    return _EXTRA_ITEMS.get(item_id)
