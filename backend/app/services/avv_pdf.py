"""app/services/avv_pdf.py — render the signed AVV to a PDF (NUM-412).

The PDF carries:
- A cover page with the signature metadata (workspace, signer, timestamp,
  version, locale, IP/user-agent) so the document is self-describing as a
  legal record.
- The DE body, then the EN body, in a clean serif layout.

Pure-Python rendering via reportlab so no system libs are required. The
markdown source supports a tiny subset: ``#`` / ``##`` / ``###`` headings,
blockquotes (``> ``), bullet lists (``- ``), inline ``**bold**``. Anything
else falls through as a plain paragraph — adequate for the legal copy held
in :mod:`app.legal.avv`.
"""

from __future__ import annotations

import io
import re
import uuid
from datetime import datetime

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
)

from app.legal.avv import AVV_DOCUMENT


_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_URL_RE = re.compile(r"(https?://\S+)")


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()["BodyText"]
    return {
        "h1": ParagraphStyle(
            "AVVH1",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=18,
            leading=22,
            spaceBefore=12,
            spaceAfter=10,
        ),
        "h2": ParagraphStyle(
            "AVVH2",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=14,
            leading=18,
            spaceBefore=10,
            spaceAfter=6,
        ),
        "h3": ParagraphStyle(
            "AVVH3",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=11,
            leading=14,
            spaceBefore=8,
            spaceAfter=4,
        ),
        "body": ParagraphStyle(
            "AVVBody",
            parent=base,
            fontName="Helvetica",
            fontSize=9.5,
            leading=13,
            alignment=TA_LEFT,
            spaceAfter=4,
        ),
        "bullet": ParagraphStyle(
            "AVVBullet",
            parent=base,
            fontName="Helvetica",
            fontSize=9.5,
            leading=13,
            leftIndent=14,
            bulletIndent=2,
            spaceAfter=2,
        ),
        "quote": ParagraphStyle(
            "AVVQuote",
            parent=base,
            fontName="Helvetica-Oblique",
            fontSize=9,
            leading=12,
            leftIndent=12,
            textColor=colors.grey,
            spaceAfter=6,
        ),
        "meta": ParagraphStyle(
            "AVVMeta",
            parent=base,
            fontName="Helvetica",
            fontSize=9.5,
            leading=14,
            spaceAfter=2,
        ),
        "metaLabel": ParagraphStyle(
            "AVVMetaLabel",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=9.5,
            leading=14,
            spaceAfter=2,
        ),
    }


def _inline(text: str) -> str:
    """Escape XML and apply bold/url markup for reportlab Paragraphs."""
    text = (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    text = _BOLD_RE.sub(r"<b>\1</b>", text)
    text = _URL_RE.sub(r'<font color="#1a4fa3">\1</font>', text)
    return text


def _flow_markdown(body: str, styles: dict[str, ParagraphStyle]) -> list:
    """Convert the supported markdown subset into reportlab Flowables."""
    flow: list = []
    for raw in body.splitlines():
        line = raw.rstrip()
        if not line.strip():
            flow.append(Spacer(1, 4))
            continue
        if line.startswith("# "):
            flow.append(Paragraph(_inline(line[2:].strip()), styles["h1"]))
        elif line.startswith("## "):
            flow.append(Paragraph(_inline(line[3:].strip()), styles["h2"]))
        elif line.startswith("### "):
            flow.append(Paragraph(_inline(line[4:].strip()), styles["h3"]))
        elif line.startswith("> "):
            flow.append(Paragraph(_inline(line[2:].strip()), styles["quote"]))
        elif line.startswith("- "):
            flow.append(
                Paragraph(_inline(line[2:].strip()), styles["bullet"], bulletText="•")
            )
        else:
            flow.append(Paragraph(_inline(line.strip()), styles["body"]))
    return flow


def render_signed_avv_pdf(
    *,
    signature_id: uuid.UUID,
    workspace_id: uuid.UUID,
    workspace_name: str,
    signer_email: str,
    signer_name: str | None,
    signed_at: datetime,
    locale: str,
    ip_address: str | None,
    user_agent: str | None,
) -> bytes:
    """Return the PDF bytes for the signed AVV — cover page + DE + EN bodies."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
        title="Numi AVV / Data Processing Agreement",
        author=AVV_DOCUMENT.provider_name,
    )
    styles = _styles()

    cover: list = [
        Paragraph("Numi — Auftragsverarbeitungsvereinbarung (AVV)", styles["h1"]),
        Paragraph("Signed copy / Unterzeichnete Fassung", styles["h2"]),
        Spacer(1, 12),
        Paragraph(
            f"<b>Processor / Auftragsverarbeiter:</b> {_inline(AVV_DOCUMENT.provider_name)}",
            styles["meta"],
        ),
        Paragraph(
            f"<b>Contact / Kontakt:</b> {_inline(AVV_DOCUMENT.provider_address)}",
            styles["meta"],
        ),
        Spacer(1, 12),
        Paragraph("Signature record / Unterschriftsdaten", styles["h3"]),
        Paragraph(f"<b>Workspace:</b> {_inline(workspace_name)}", styles["meta"]),
        Paragraph(f"<b>Workspace ID:</b> {workspace_id}", styles["meta"]),
        Paragraph(
            f"<b>Signer / Unterzeichner:</b> "
            f"{_inline(signer_name or signer_email)} ({_inline(signer_email)})",
            styles["meta"],
        ),
        Paragraph(
            f"<b>Signed at / Unterzeichnet am:</b> "
            f"{signed_at.strftime('%Y-%m-%d %H:%M:%S %Z')}",
            styles["meta"],
        ),
        Paragraph(f"<b>AVV version:</b> {AVV_DOCUMENT.version}", styles["meta"]),
        Paragraph(f"<b>Locale read at signing:</b> {locale}", styles["meta"]),
        Paragraph(
            f"<b>IP address:</b> {ip_address or 'n/a'}", styles["meta"]
        ),
        Paragraph(
            f"<b>User agent:</b> {_inline(user_agent or 'n/a')}", styles["meta"]
        ),
        Paragraph(f"<b>Signature ID:</b> {signature_id}", styles["meta"]),
        Spacer(1, 18),
        Paragraph(
            "By signing during onboarding, the signer declares to act on "
            "behalf of and with authority for the Controller workspace named "
            "above. The body that follows is the binding text in both German "
            "and English; the German version prevails in case of conflict.",
            styles["body"],
        ),
        PageBreak(),
    ]

    flow = cover
    flow.extend(_flow_markdown(AVV_DOCUMENT.body_de, styles))
    flow.append(PageBreak())
    flow.extend(_flow_markdown(AVV_DOCUMENT.body_en, styles))

    doc.build(flow)
    return buf.getvalue()
