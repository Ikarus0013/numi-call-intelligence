from pydantic import BaseModel, Field

POSITIVE_ISSUE_TAGS: frozenset[str] = frozenset({"good_call"})


class CoachingResult(BaseModel):
    overall_score: int = Field(ge=0, le=100)
    summary: str
    strengths: list[str]
    improvements: list[str]
    objection_handling_score: int = Field(ge=0, le=100)
    discovery_score: int = Field(ge=0, le=100)
    issue_tags: list[str]
