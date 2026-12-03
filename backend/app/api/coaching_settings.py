"""app/api/coaching_settings.py — rubric templates + workspace defaults (NUM-431).

Two endpoints:

- ``GET /coaching/rubric-templates``       List the four starter templates so
                                            the onboarding UI can render a
                                            picker without mirroring the
                                            Python rubric definitions.
- ``PATCH /coaching/settings``             Set the active workspace's default
                                            rubric template. Owner / manager
                                            roles only — reps cannot change
                                            workspace-wide coaching config.

Routes are scoped to the caller's active workspace via
:class:`app.core.principal.Principal`; the workspace id is never read from
the URL or body.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import current_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.models.workspace import Workspace
from app.services.coaching_v2.rubrics import (
    STARTER_TEMPLATES,
    RubricTemplate,
    list_templates,
)

router = APIRouter(prefix="/coaching", tags=["coaching-settings"])


# ---------------------------------------------------------------------------
# Response schemas
# ---------------------------------------------------------------------------


class RubricItemSummary(BaseModel):
    id: str
    description: str
    dimension: str
    weight: float


class RubricTemplateOut(BaseModel):
    id: str
    motion: str
    name: str
    description: str
    item_count: int
    items: list[RubricItemSummary]


class CoachingSettingsOut(BaseModel):
    default_rubric_template_id: str


class UpdateCoachingSettingsRequest(BaseModel):
    default_rubric_template_id: str = Field(min_length=1)


def _to_template_out(template: RubricTemplate) -> RubricTemplateOut:
    return RubricTemplateOut(
        id=template.id,
        motion=template.motion,
        name=template.name,
        description=template.description,
        item_count=len(template.items),
        items=[
            RubricItemSummary(
                id=it.id,
                description=it.description,
                dimension=it.dimension,
                weight=it.weight,
            )
            for it in template.items
        ],
    )


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/rubric-templates", response_model=list[RubricTemplateOut])
def list_rubric_templates(
    _: Annotated[Principal, Depends(current_principal)],
) -> list[RubricTemplateOut]:
    """Return the four starter rubric templates.

    Auth required so reps can see the active template their workspace uses
    (informational), but the response itself is workspace-independent.
    """
    return [_to_template_out(t) for t in list_templates()]


@router.get("/settings", response_model=CoachingSettingsOut)
def read_coaching_settings(
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> CoachingSettingsOut:
    """Return the active workspace's coaching settings."""
    workspace = db.query(Workspace).filter(Workspace.id == principal.workspace_id).first()
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found"
        )
    return CoachingSettingsOut(
        default_rubric_template_id=workspace.default_rubric_template_id,
    )


@router.patch("/settings", response_model=CoachingSettingsOut)
def update_coaching_settings(
    body: UpdateCoachingSettingsRequest,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> CoachingSettingsOut:
    """Set the workspace's default coaching rubric.

    Manager only — reps cannot reconfigure workspace-wide coaching.
    The template id must be one of the in-code starter templates; arbitrary
    strings are rejected so we never persist an id that won't resolve at
    coaching time.
    """
    if principal.role != "manager":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a workspace manager can change coaching settings",
        )
    if body.default_rubric_template_id not in STARTER_TEMPLATES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unknown rubric template id {body.default_rubric_template_id!r}. "
                f"Choose one of: {sorted(STARTER_TEMPLATES)}"
            ),
        )

    workspace = db.query(Workspace).filter(Workspace.id == principal.workspace_id).first()
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Workspace not found"
        )
    workspace.default_rubric_template_id = body.default_rubric_template_id
    db.commit()
    db.refresh(workspace)
    return CoachingSettingsOut(
        default_rubric_template_id=workspace.default_rubric_template_id,
    )
