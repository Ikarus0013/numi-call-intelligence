"""Vendored legal copy served from the backend (NUM-412).

The wizard renders the document body inline so the customer is forced to
read it before signing. Versioned by slug — bumping the slug invalidates
prior signatures for the purpose of "do they need to re-sign" checks but
does NOT mutate the ledger row for prior versions.
"""
