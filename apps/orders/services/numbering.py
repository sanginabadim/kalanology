"""Order numbers — ``ORD-YYYYMMDD-00001`` (Phase 6).

The human-readable number embeds the order's primary key, which only exists
*after* the row is written. :func:`place_order` therefore inserts the row with
a short-lived placeholder and replaces it in the same transaction: outside
that transaction the placeholder is never visible, and the committed number is
unique and stable. No counter table, no global sequence and no external
package is involved.

The date is Gregorian (``Asia/Tehran`` local date of the order itself); a
Jalali calendar is a later concern, deliberately out of scope here.
"""

import uuid

from django.utils import timezone

ORDER_NUMBER_PREFIX = "ORD"
ORDER_NUMBER_DATE_FORMAT = "%Y%m%d"
ORDER_NUMBER_SEQUENCE_WIDTH = 5

#: Marker used for the initial insert (see the module docstring). Prefixed so a
#: leaked placeholder could never be mistaken for a real order number.
ORDER_NUMBER_PLACEHOLDER_PREFIX = "TMP"


def placeholder_number():
    """Return a temporary, unique value used for the very first ``INSERT``."""
    return f"{ORDER_NUMBER_PLACEHOLDER_PREFIX}-{uuid.uuid4().hex[:28]}"


def build_order_number(order, *, date=None):
    """Return the final number for ``order``: ``ORD-YYYYMMDD-00001``.

    ``date`` is only passed by tests; by default the order's own creation date
    (in local time) is used.
    """
    if date is None:
        date = timezone.localtime(order.created_at).date()
    sequence = order.pk if order.pk is not None else 0
    return (
        f"{ORDER_NUMBER_PREFIX}-{date.strftime(ORDER_NUMBER_DATE_FORMAT)}-"
        f"{sequence:0{ORDER_NUMBER_SEQUENCE_WIDTH}d}"
    )