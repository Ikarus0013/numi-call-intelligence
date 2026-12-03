"""Source guard for the follow-up email rendering (NUM-747, R4).

The coaching pipeline's follow-up email body is LLM-generated and can be
attacker-influenced via the call transcript (prompt injection). Two
invariants protect us:

  (a) The email is **never auto-sent** — only previewed for the rep, who
      copies it or opens it in their mail client.
  (b) The email body is **never rendered as raw HTML** — React's default
      text rendering escapes any tags the LLM emits.

This file pins both invariants by static-reading the relevant frontend
component. We use a source guard rather than a JS unit test because the
frontend has no Jest/Vitest runner — only Playwright E2E. A regression
here (adding `dangerouslySetInnerHTML`, swapping `<pre>` for a raw HTML
render, or wiring a fetch/POST send) breaks CI loudly.
"""

from __future__ import annotations

from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
EMAIL_DRAFT_CARD = (
    REPO_ROOT
    / "cc-intelligence"
    / "frontend"
    / "components"
    / "ui"
    / "EmailDraftCard.tsx"
)


@pytest.fixture(scope="module")
def email_draft_card_source() -> str:
    assert EMAIL_DRAFT_CARD.exists(), f"missing component: {EMAIL_DRAFT_CARD}"
    return EMAIL_DRAFT_CARD.read_text(encoding="utf-8")


def test_email_body_is_not_rendered_as_raw_html(email_draft_card_source: str) -> None:
    """The card must never call dangerouslySetInnerHTML on the body."""
    assert "dangerouslySetInnerHTML" not in email_draft_card_source, (
        "EmailDraftCard must not use dangerouslySetInnerHTML — the email "
        "body is LLM-generated and can carry prompt-injection HTML."
    )


def test_email_body_is_text_rendered_in_pre_block(email_draft_card_source: str) -> None:
    """Sanity-check the safe rendering pattern is still in place."""
    assert "<pre" in email_draft_card_source and "{body}" in email_draft_card_source, (
        "EmailDraftCard should render the body inside a <pre>{body}</pre> "
        "block so React escapes the text. If the render changed, update "
        "this assertion alongside a manual XSS review."
    )


def test_email_is_never_auto_sent(email_draft_card_source: str) -> None:
    """No outbound send: no fetch/axios/sendEmail call from the card."""
    forbidden_markers = (
        "fetch(",
        "axios",
        "sendEmail",
        "/api/email",
        "/api/send",
    )
    offenders = [m for m in forbidden_markers if m in email_draft_card_source]
    assert not offenders, (
        "EmailDraftCard must not initiate any send — the rep copies the "
        "draft or opens it in their mail client. Found suspicious markers: "
        f"{offenders}"
    )


def test_email_only_path_out_is_mailto_or_clipboard(email_draft_card_source: str) -> None:
    """The two allowed user-initiated paths must still be the only ones."""
    assert "mailto:" in email_draft_card_source, (
        "EmailDraftCard should still expose a mailto: link for the rep."
    )
    assert "clipboard" in email_draft_card_source, (
        "EmailDraftCard should still expose a clipboard copy action."
    )
