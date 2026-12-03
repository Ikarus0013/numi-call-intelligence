"""Backwards-compat shim: re-exports the canonical hubspot_adapter interface.

V1 coaching code (coaching_v1/__init__.py) imports from app.services.hubspot.
New code should import from app.services.hubspot_adapter directly so it can
also use fetch_deal_for_engagement and the data-framing helpers.
"""

from app.services.hubspot_adapter import (  # noqa: F401
    fetch_deal_for_engagement,
    get_deal_id_for_engagement,
    update_deal_note,
    update_deal_property,
)
