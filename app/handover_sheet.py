"""Compatibility entry point for the shift handover sheet feature.

The canonical implementation lives in :mod:`app.handover`; this module only
re-exports its public surface so alternate import paths keep working.
"""

from app.handover import (  # noqa: F401
    LABEL_NO_REVIEW,
    LABEL_SEAT_THIS_SHIFT,
    LABEL_SEND_REVIEW,
    LABEL_WAIT_RECEIPT,
    SEAT_CAPACITY,
    SEAT_CODE,
    TITLE,
    build_sheet,
    build_handover_sheet,
    direction_of,
    edition_view,
    get_handover_sheet,
    handover_sheet,
    record_intake,
    read_sheet,
    register_lookups,
    register_receipt,
    ratio_text,
    resolve_pair,
    seed_story,
)
