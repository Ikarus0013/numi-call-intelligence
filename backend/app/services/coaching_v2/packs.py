"""Methodology packs: MEDDIC, BANT, and bring-your-own-rubric (NUM-851).

A MethodologyPack is configuration over the tribunal: it defines criteria
mapped to the RubricItem interface so the tribunal engine (rater.py) runs
them with identical citation-forcing and not_assessable (n/a) semantics.

Built-in packs: MEDDIC, BANT.
Adding a new built-in pack: define a MethodologyPack below and add it to
ALL_PACKS. Zero changes to rater.py required.

Bring-your-own-rubric: call load_pack_from_dict(data) with a dict that
conforms to PACK_SCHEMA. The returned MethodologyPack plugs into the same
tribunal path via rate_rubric(pack=...).

Schema enforced by validate_pack_schema(); the doc lives in PACK_SCHEMA +
CRITERION_SCHEMA so external tooling can inspect it without running Python.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.services.coaching_v2.rubrics import (
    _ALL_CALL_TYPES,
    CallType,
    RubricItem,
    RubricTemplate,
    register_item,
    register_template,
)

# ---------------------------------------------------------------------------
# JSON Schema — for documentation and external validation
# ---------------------------------------------------------------------------

CRITERION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["id", "description", "dimension"],
    "additionalProperties": False,
    "properties": {
        "id": {
            "type": "string",
            "pattern": "^[a-z][a-z0-9_]*$",
            "description": "Stable snake_case identifier. Never rename after first use.",
        },
        "description": {
            "type": "string",
            "minLength": 10,
            "description": (
                "Observable yes/no/partial question for the rater. "
                "Phrase it so the only honest answers are yes/no/partial/n/a."
            ),
        },
        "dimension": {
            "type": "string",
            "minLength": 1,
            "description": (
                "Score dimension. Use standard values (overall, discovery, "
                "bant_coverage, objection_handling, demo_engagement) for "
                "compatibility with derive_scores(), or a pack-specific string "
                "for pack-internal grouping."
            ),
        },
        "weight": {
            "type": "number",
            "minimum": 0.1,
            "maximum": 5.0,
            "description": "Aggregation weight. Defaults to 1.0.",
        },
        "evidence_required": {
            "type": "boolean",
            "description": (
                "The tribunal always enforces citation-forcing: yes/partial "
                "without a cited event_id is auto-downgraded. This field "
                "exists for schema documentation only; set to true."
            ),
        },
        "applies_to_call_types": {
            "type": "array",
            "items": {"type": "string", "enum": list(_ALL_CALL_TYPES)},
            "description": "Restrict to specific call types. Omit to apply to all.",
        },
        "good_example": {
            "type": "string",
            "description": "Representative passing quote or scenario.",
        },
        "bad_example": {
            "type": "string",
            "description": "Representative failing quote or scenario.",
        },
    },
}

PACK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["pack_id", "name", "description", "criteria"],
    "additionalProperties": False,
    "properties": {
        "pack_id": {
            "type": "string",
            "pattern": "^[a-z][a-z0-9_]*$",
            "description": "Stable unique slug. Becomes the template_id in rubric output.",
        },
        "name": {
            "type": "string",
            "minLength": 1,
            "description": "Human-readable pack name.",
        },
        "description": {
            "type": "string",
            "minLength": 30,
            "description": (
                "Rater-facing orientation prompt (2-3 sentences). "
                "Tells the rater what methodology is being applied."
            ),
        },
        "criteria": {
            "type": "array",
            "minItems": 1,
            "maxItems": 20,
            "items": CRITERION_SCHEMA,
            "description": "The scoring criteria. Each maps to a RubricItem.",
        },
    },
}

_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


def validate_pack_schema(data: Any) -> list[str]:
    """Validate a raw value against PACK_SCHEMA. Returns a list of error messages.

    An empty list means the data is valid. Does not require jsonschema; the
    validation is done inline so packs.py has no extra dependencies.
    """
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["root: must be an object"]

    for key in ("pack_id", "name", "description", "criteria"):
        if key not in data:
            errors.append(f"root: missing required field '{key}'")

    pack_id = data.get("pack_id")
    if isinstance(pack_id, str):
        if not _ID_PATTERN.match(pack_id):
            errors.append(f"pack_id: must match ^[a-z][a-z0-9_]*$, got {pack_id!r}")
    elif pack_id is not None:
        errors.append("pack_id: must be a string")

    name = data.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        errors.append("name: must be a non-empty string")

    desc = data.get("description")
    if isinstance(desc, str):
        if len(desc.strip()) < 30:
            errors.append("description: must be at least 30 characters")
    elif desc is not None:
        errors.append("description: must be a string")

    criteria = data.get("criteria")
    if criteria is not None:
        if not isinstance(criteria, list):
            errors.append("criteria: must be an array")
        elif not criteria:
            errors.append("criteria: must have at least 1 item")
        else:
            seen: set[str] = set()
            for idx, c in enumerate(criteria):
                p = f"criteria[{idx}]"
                if not isinstance(c, dict):
                    errors.append(f"{p}: must be an object")
                    continue
                for req in ("id", "description", "dimension"):
                    if req not in c:
                        errors.append(f"{p}: missing required field '{req}'")
                cid = c.get("id")
                if isinstance(cid, str):
                    if not _ID_PATTERN.match(cid):
                        errors.append(f"{p}.id: must match snake_case pattern, got {cid!r}")
                    elif cid in seen:
                        errors.append(f"{p}.id: duplicate id {cid!r}")
                    else:
                        seen.add(cid)
                w = c.get("weight")
                if w is not None:
                    if not isinstance(w, (int, float)):
                        errors.append(f"{p}.weight: must be a number")
                    elif not (0.1 <= float(w) <= 5.0):
                        errors.append(f"{p}.weight: must be in [0.1, 5.0], got {w}")
                act = c.get("applies_to_call_types")
                if act is not None:
                    if not isinstance(act, list):
                        errors.append(f"{p}.applies_to_call_types: must be an array")
                    else:
                        valid_ct = set(_ALL_CALL_TYPES)
                        for ct in act:
                            if ct not in valid_ct:
                                errors.append(
                                    f"{p}.applies_to_call_types: unknown call_type {ct!r}"
                                )

    return errors


# ---------------------------------------------------------------------------
# MethodologyPack dataclass
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MethodologyPack:
    """A named methodology pack: MEDDIC, BANT, or a custom workspace pack.

    Internally converts to a RubricTemplate so the tribunal engine consumes
    it without modification. Registered in ALL_PACKS for built-in packs;
    passed directly via rate_rubric(pack=...) for workspace-custom packs.
    """

    pack_id: str
    name: str
    description: str
    criteria: tuple[RubricItem, ...]

    def to_template(self) -> RubricTemplate:
        return RubricTemplate(
            id=self.pack_id,
            motion=self.pack_id,
            name=self.name,
            description=self.description,
            items=self.criteria,
        )


# ---------------------------------------------------------------------------
# Built-in pack: MEDDIC
# ---------------------------------------------------------------------------

_MEDDIC_DESCRIPTION = (
    "You are scoring a B2B sales call using the MEDDIC qualification "
    "framework (Metrics, Economic Buyer, Decision Criteria, Decision Process, "
    "Identify Pain, Champion). The rep's job is to surface evidence for each "
    "letter of MEDDIC during the call. Score only what is explicitly "
    "evidenced in the event timeline."
)

_MEDDIC_CRITERIA: tuple[RubricItem, ...] = (
    RubricItem(
        id="meddic_metrics",
        description=(
            "Did the rep surface or confirm quantified evidence of the "
            "problem's impact — numbers, time, money, or percentage? Cite "
            "the event(s) where a metric was named or confirmed."
        ),
        dimension="discovery",
        weight=2.0,
        good_example=(
            "Prospect: 'Wir verlieren ca. 30% unserer Leads in der ersten "
            "Woche, das sind grob 50k€ pro Quartal.'"
        ),
        bad_example=(
            "Rep asks about pain but prospect only says 'it's a problem' "
            "with no numbers; rep never digs for a quantified impact."
        ),
    ),
    RubricItem(
        id="meddic_economic_buyer",
        description=(
            "Did the rep identify the person who controls the budget and can "
            "sign off on the purchase — not just an influencer or champion? "
            "Cite the event where the economic buyer was named or confirmed."
        ),
        dimension="bant_coverage",
        weight=2.0,
        good_example=(
            "'Wer gibt das Budget final frei — ist das Ihr CFO oder liegt "
            "das in Ihrem VP-Budget?' Prospect: 'Das entscheidet unser CFO "
            "Thomas.'"
        ),
        bad_example=(
            "Rep asks 'wer ist beteiligt?' and gets 'a few stakeholders' "
            "but never pins down who controls budget."
        ),
    ),
    RubricItem(
        id="meddic_decision_criteria",
        description=(
            "Did the rep uncover the specific criteria the buyer will use to "
            "evaluate vendors or make the final decision (e.g. integrations, "
            "compliance, pricing model, must-have features)? Cite the event."
        ),
        dimension="discovery",
        weight=2.0,
        good_example=(
            "Prospect: 'Für uns muss es DSGVO-konform sein, direkt an "
            "Salesforce anbinden und unter 500€/Monat bleiben.'"
        ),
        bad_example=(
            "Rep asks 'was ist Ihnen wichtig?' and prospect says 'quality "
            "and price' — no specific criteria surfaced."
        ),
    ),
    RubricItem(
        id="meddic_decision_process",
        description=(
            "Did the rep map the steps, stakeholders, and timeline involved "
            "in reaching a decision — i.e. who does what, in what order, and "
            "by when? Cite the event(s)."
        ),
        dimension="bant_coverage",
        weight=2.0,
        good_example=(
            "Prospect: 'Wir brauchen ein internes OK vom IT-Team, dann "
            "schicke ich das an den CFO, der entscheidet bis Ende Q3.'"
        ),
        bad_example=(
            "Rep gets a rough date ('sometime in Q4') but never asks what "
            "steps or approvals happen before a decision."
        ),
    ),
    RubricItem(
        id="meddic_identify_pain",
        description=(
            "Did the rep surface a specific, business-level pain — not just "
            "a feature request — and confirm its urgency or impact? Cite the "
            "pain_point or goal event."
        ),
        dimension="discovery",
        weight=3.0,
        good_example=(
            "Prospect: 'Unsere SDRs verbringen 40% der Zeit mit manuellem "
            "Logging — das ist der Grund, warum wir jetzt schauen.'"
        ),
        bad_example=(
            "Prospect lists a feature they want ('automated emails') but the "
            "underlying business pain is never articulated."
        ),
    ),
    RubricItem(
        id="meddic_champion",
        description=(
            "Did the rep identify an internal advocate who wants this "
            "solution to succeed and has influence with the economic buyer? "
            "Cite the event where a champion was named or qualified."
        ),
        dimension="overall",
        weight=2.0,
        good_example=(
            "Rep: 'Gibt es intern jemanden, dem das Thema besonders wichtig "
            "ist — jemanden, der das voranbringen würde?' Prospect: 'Ja, "
            "unser Head of Sales Anna — sie hat das Budget-Request schon "
            "vorbereitet.'"
        ),
        bad_example=(
            "Rep speaks only with one contact who says 'I'll pass it on' "
            "without the rep qualifying their internal influence."
        ),
    ),
)

MEDDIC = MethodologyPack(
    pack_id="meddic",
    name="MEDDIC",
    description=_MEDDIC_DESCRIPTION,
    criteria=_MEDDIC_CRITERIA,
)


# ---------------------------------------------------------------------------
# Built-in pack: BANT
# ---------------------------------------------------------------------------

_BANT_DESCRIPTION = (
    "You are scoring a B2B sales call using the BANT qualification framework "
    "(Budget, Authority, Need, Timeline). The rep's job is to surface evidence "
    "for each BANT element during the call. Score only what is explicitly "
    "evidenced in the event timeline; n/a is appropriate when a BANT element "
    "was genuinely not applicable to this call stage."
)

_BANT_CRITERIA: tuple[RubricItem, ...] = (
    RubricItem(
        id="bant_budget",
        description=(
            "Did the rep confirm budget availability — either a range, prior "
            "spend reference, approval process, or an explicit statement that "
            "budget exists (or does not)? Cite the relevant pricing_mention "
            "or question event."
        ),
        dimension="bant_coverage",
        weight=2.0,
        good_example=(
            "'Haben Sie ein grobes Budget im Kopf, oder müsste das erst "
            "genehmigt werden?' Prospect: 'Wir haben ~20k€ für Q3 "
            "eingeplant.'"
        ),
        bad_example="Rep discusses the solution end-to-end without ever raising budget.",
    ),
    RubricItem(
        id="bant_authority",
        description=(
            "Did the rep confirm whether the person they are speaking with "
            "has authority to make or significantly influence the buying "
            "decision? Cite the stakeholder question or answer event."
        ),
        dimension="bant_coverage",
        weight=2.0,
        good_example=(
            "'Entscheiden Sie das allein, oder ist da noch jemand "
            "involviert?' Prospect: 'Ich entscheide das mit unserem CFO "
            "gemeinsam.'"
        ),
        bad_example=(
            "Rep assumes the prospect is the sole decision-maker without "
            "asking; no stakeholder question in the timeline."
        ),
    ),
    RubricItem(
        id="bant_need",
        description=(
            "Did the rep surface and confirm a specific business need, "
            "problem, or goal that the solution addresses? Cite the "
            "pain_point or goal event."
        ),
        dimension="discovery",
        weight=2.0,
        good_example=(
            "Prospect confirms: 'Wir brauchen eine bessere Möglichkeit, "
            "unsere Calls zu reviewen — das dauert heute zu lang.'"
        ),
        bad_example=(
            "Rep pitches features without confirming a specific need; "
            "prospect never articulates a problem."
        ),
    ),
    RubricItem(
        id="bant_timeline",
        description=(
            "Did the rep surface when the buyer intends to make a decision "
            "or start implementation, AND what is driving that date? Cite "
            "the event where timeline and trigger were discussed."
        ),
        dimension="bant_coverage",
        weight=1.0,
        good_example=(
            "'Bis wann möchten Sie eine Entscheidung treffen — und was "
            "treibt dieses Timing?' Prospect: 'Bis Ende Q3, weil wir dann "
            "unser neues SDR-Team einarbeiten.'"
        ),
        bad_example=(
            "Rep gets 'sometime soon' but never pins down a date or the "
            "underlying trigger."
        ),
    ),
)

BANT = MethodologyPack(
    pack_id="bant",
    name="BANT",
    description=_BANT_DESCRIPTION,
    criteria=_BANT_CRITERIA,
)


# ---------------------------------------------------------------------------
# Public registry
# ---------------------------------------------------------------------------

ALL_PACKS: dict[str, MethodologyPack] = {
    p.pack_id: p
    for p in (MEDDIC, BANT)
}


# Register built-in pack templates and items into the rubrics registry
# so get_template() and item_by_id() resolve them without engine changes.
for _pack in ALL_PACKS.values():
    register_template(_pack.to_template())
    for _item in _pack.criteria:
        register_item(_item)


# ---------------------------------------------------------------------------
# Bring-your-own-rubric loader
# ---------------------------------------------------------------------------


def load_pack_from_dict(data: dict[str, Any]) -> MethodologyPack:
    """Parse and validate a workspace-defined pack dict into a MethodologyPack.

    Raises ValueError with a human-readable message if the data does not
    conform to PACK_SCHEMA.

    The returned pack is NOT added to ALL_PACKS — workspace packs are
    scoped to a single rate_rubric() call via the pack= parameter.
    """
    errors = validate_pack_schema(data)
    if errors:
        raise ValueError(
            f"Pack schema validation failed ({len(errors)} error(s)):\n"
            + "\n".join(f"  - {e}" for e in errors)
        )

    criteria: list[RubricItem] = []
    for c in data["criteria"]:
        act_raw = c.get("applies_to_call_types")
        if act_raw:
            act: tuple[CallType, ...] = tuple(ct for ct in act_raw if ct in set(_ALL_CALL_TYPES))
        else:
            act = _ALL_CALL_TYPES
        criteria.append(
            RubricItem(
                id=c["id"],
                description=c["description"],
                dimension=c["dimension"],
                weight=float(c.get("weight") or 1.0),
                applies_to_call_types=act,
                good_example=c.get("good_example"),
                bad_example=c.get("bad_example"),
            )
        )

    return MethodologyPack(
        pack_id=data["pack_id"],
        name=data["name"],
        description=data["description"],
        criteria=tuple(criteria),
    )
