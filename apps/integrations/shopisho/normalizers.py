"""Value normalisation for Shopisho list records (pure functions, no I/O).

Digits
    Shopisho prices may carry Persian (۰-۹) or Arabic-Indic (٠-٩) digits and
    thousand separators. ``normalize_persian_digits`` (shared with the
    accounts/orders forms) converts both scripts to English digits; the
    separators ("," / "٬" / NBSP) are stripped afterwards.

Currency unit
    The only unit this project renders everywhere is «تومان»
    (``core/templatetags/formatting.py::money``). A price is therefore only
    accepted when «تومان» is explicitly present in the text; «ریال» or any
    other / missing unit is reported as ambiguous and never guessed — a
    silently mis-scaled price is far more expensive than a rejected record.

Phase 1: nothing here writes to the database; parsed amounts are reported by
the dry-run command as validity counters only, never printed.
"""

from decimal import Decimal, InvalidOperation

from apps.accounts.utils import normalize_persian_digits

#: The one unit this store sells in (see ``formatting.money``).
ACCEPTED_UNIT = "تومان"

#: Units / texts that make a price ambiguous rather than missing.
AMBIGUOUS_UNITS = ("ریال", "IRR", "IRT", "تومان۱۰", "تومان قدیم")

_SEPARATORS = str.maketrans("", "", ",٬،  –")


class PriceAmbiguity(ValueError):
    """The price text is present but its unit/scale cannot be proven.

    The exception message is a fixed, non-identifying reason code on purpose:
    it may end up in logs, and the raw price text must never leak there.
    """


def parse_price(text):
    """Return the integer Toman amount of ``text`` or raise.

    ``None`` when no amount is present at all (missing field). Raises
    :class:`PriceAmbiguity` with a fixed reason code when the value cannot be
    trusted — the raw text is never embedded in the message.
    """
    if text is None:
        return None
    cleaned = normalize_persian_digits(str(text)).translate(_SEPARATORS)
    if not cleaned.strip():
        return None
    if any(unit in cleaned for unit in AMBIGUOUS_UNITS):
        raise PriceAmbiguity("ambiguous currency unit")
    if ACCEPTED_UNIT not in cleaned:
        raise PriceAmbiguity("currency unit not provable")
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if not digits:
        raise PriceAmbiguity("no digits in price text")
    try:
        amount = Decimal(digits)
    except InvalidOperation as exc:  # pragma: no cover — digits only
        raise PriceAmbiguity("unparseable price text") from exc
    if amount <= 0:
        raise PriceAmbiguity("non-positive price")
    return amount


#: Stock states this project understands (see
#: ``suppliers.models.SupplierProduct.Availability``). Anything else in the
#: source data is reported, never assumed.
#:
#: Phase 2-A: the real partner panel observed in the browser uses WooCommerce
#: style values ``instock`` / ``outofstock`` (lowercase, no separator), while
#: earlier synthetic tests used ``available`` / ``out_of_stock``. Both spellings
#: are accepted here as *source* values; mapping them onto the internal
#: ``Availability`` enum happens in a later apply phase, not in the parser.
#: ``onbackorder`` (and anything else) stays unknown until its commercial
#: meaning is confirmed — never auto-mapped to available/out of stock.
KNOWN_STOCK_STATUSES = frozenset(
    {"available", "out_of_stock", "instock", "outofstock"}
)
