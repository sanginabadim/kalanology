"""Offline parser for the Shopisho partner list (Phase 1, read-only).

The browser shows the product list inside a ``window.mdProductData`` JavaScript
variable. This parser extracts that JSON block from *saved* HTML and validates
each record — it never touches the network, the database or any credential.

Synthetic fixture only: no real Shopisho HTML exists in this repository yet,
so tests use a small documented fixture with the same *shape*.
"""

import json
import re

from .normalizers import KNOWN_STOCK_STATUSES, PriceAmbiguity, parse_price

#: Marker assigned in the partner panel page.
MD_MARKER = "window.mdProductData"

#: Stripped HTML tags inside ``price_html`` before unit detection.
_TAG_RE = re.compile(r"<[^>]+>")


class MdProductDataNotFound(ValueError):
    """The HTML carries no ``window.mdProductData`` block."""


class MdProductDataInvalid(ValueError):
    """The block was found but is not parseable JSON."""


def _extract_json_array(html):
    """Return the raw JSON text of the ``window.mdProductData`` array."""
    index = html.find(MD_MARKER)
    if index < 0:
        raise MdProductDataNotFound("mdProductData block not found")
    equals = html.find("=", index + len(MD_MARKER))
    if equals < 0:
        raise MdProductDataInvalid("mdProductData assignment not found")
    start = html.find("[", equals)
    if start < 0:
        raise MdProductDataInvalid("mdProductData array not found")
    depth = 0
    in_string = False
    string_quote = ""
    escaped = False
    for pos in range(start, len(html)):
        char = html[pos]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == string_quote:
                in_string = False
            continue
        if char in ("'", '"'):
            in_string = True
            string_quote = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return html[start : pos + 1]
    raise MdProductDataInvalid("mdProductData array is truncated")


def _strip_tags(text):
    """Remove HTML tags so ``price_html`` values become plain text."""
    return _TAG_RE.sub(" ", str(text))


def _extract_section(html, marker, occurrence=0):
    """Return the raw HTML of one ``<span ...marker...>...</span>`` section.

    Span-balanced: counts nested ``<span`` / ``</span>`` so the section ends
    at its own closing tag. ``occurrence`` selects the n-th match (0-based).
    Returns ``(section_html, count)`` where ``count`` is the total number of
    matches of ``marker`` in ``html``.
    """
    count = html.count(marker)
    pos = -1
    for _ in range(occurrence + 1):
        pos = html.find(marker, pos + 1)
        if pos < 0:
            return None, count
    tag_open = html.rfind("<span", 0, pos)
    if tag_open < 0:
        return None, count
    depth = 0
    idx = tag_open
    while idx < len(html):
        if html.startswith("<span", idx):
            depth += 1
            idx = html.find(">", idx)
            if idx < 0:
                return None, count
            idx += 1
        elif html.startswith("</span>", idx):
            depth -= 1
            idx += len("</span>")
            if depth == 0:
                return html[tag_open:idx], count
        else:
            idx += 1
    return None, count


def extract_price_range(html):
    """Extract ``(price_buy, price_sell)`` from ``price_html`` HTML.

    ``price_buy`` comes only from the ``ppl-price-sale`` section and
    ``price_sell`` only from the ``ppl-price-original`` section. Each section
    must appear exactly once; each is stripped and validated independently
    with ``parse_price``. When the HTML is sectioned (either marker present),
    BOTH sides must be present exactly once and valid — otherwise the whole
    result is ``(None, None)`` and the caller rejects the record without
    guessing. Legacy HTML without either marker returns ``(None, None)`` so
    the caller can apply the legacy rule.

    Implementation limit: this parser expects the exact markers
    ``class="ppl-price-sale"`` and ``class="ppl-price-original"`` (double
    quotes, no additional classes on the attribute). Extra classes
    (e.g. ``class="price ppl-price-sale"``) and single-quoted attributes are
    NOT supported by this implementation and may cause the record to be
    rejected; this says nothing about what real Shopisho HTML contains.
    """
    if not isinstance(html, str):
        raise TypeError("price_html must be a string")
    buy_marker = 'class="ppl-price-sale"'
    sell_marker = 'class="ppl-price-original"'
    buy_section, buy_count = _extract_section(html, buy_marker, 0)
    sell_section, sell_count = _extract_section(html, sell_marker, 0)
    if buy_count == 0 and sell_count == 0:
        return None, None  # legacy format: caller decides
    if buy_count != 1 or sell_count != 1:
        return None, None  # missing or duplicated section: unusable
    if buy_section is None or sell_section is None:
        return None, None
    try:
        buy_amount = parse_price(_strip_tags(buy_section))
    except PriceAmbiguity:
        return None, None
    try:
        sell_amount = parse_price(_strip_tags(sell_section))
    except PriceAmbiguity:
        return None, None
    return buy_amount, sell_amount


def _valid_external_id(value):
    """Return the normalised id or ``None`` when it cannot map to external_id."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > 255:  # mirrors SupplierProduct.external_id max_length
        return None
    return text


#: Substrings of ``status_label`` that unambiguously signal availability.
_AVAILABLE_LABEL_HINTS = ("موجود", "available", "instock", "in stock")

#: Substrings of ``status_label`` that unambiguously signal unavailability.
_UNAVAILABLE_LABEL_HINTS = ("ناموجود", "اتمام", "out of stock", "outofstock", "out_of_stock")


def _label_conflicts(stock_status, status_label):
    """Return True when ``status_label`` detectably contradicts ``stock_status``.

    Only fires on explicit vocabulary above; unknown/empty labels never
    conflict. Comparison is case-insensitive for the Latin hints.
    """
    if status_label is None:
        return False
    label = str(status_label).strip()
    if not label:
        return False
    available_side = stock_status in ("available", "instock")
    unavailable_side = stock_status in ("out_of_stock", "outofstock")
    if not (available_side or unavailable_side):
        return False
    lowered = label.lower()
    says_unavailable = any(h in label or h in lowered for h in _UNAVAILABLE_LABEL_HINTS)
    # «ناموجود» contains «موجود» as a substring: when an explicit negative
    # marker is present, a bare «موجود» substring inside «ناموجود» must not
    # count as a positive hint on its own.
    without_negative = label.replace("ناموجود", "")
    lowered_without_negative = without_negative.lower()
    says_available = any(
        h in (without_negative if says_unavailable else label)
        or h in (lowered_without_negative if says_unavailable else lowered)
        for h in _AVAILABLE_LABEL_HINTS
    )
    if available_side:
        # Any explicit opposite hint is a conflict, including combined
        # labels such as «ناموجود و موجود» which carry both markers.
        return says_unavailable
    return says_available


def validate_product_records(payload):
    """Validate a decoded ``mdProductData`` list; return ``(records, report)``.

    Shared by the HTML and JSON offline paths so both use identical rules
    and counters. ``payload`` must be a list; anything else raises
    :class:`MdProductDataInvalid`. Each element is counted exactly once:
    ``total_records == valid_records + invalid_records``.
    """
    if not isinstance(payload, list):
        raise MdProductDataInvalid("mdProductData JSON is invalid")

    records = []
    seen_ids = set()
    report = {
        "total_records": len(payload),
        "valid_records": 0,
        "invalid_records": 0,
        "duplicate_ids": 0,
        "unknown_stock_status": 0,
        "parse_errors": 0,
        "status": "SUCCESS",
    }

    for item in payload:
        if not isinstance(item, dict):
            report["invalid_records"] += 1
            continue
        external_id = _valid_external_id(item.get("id"))
        if external_id is None:
            report["invalid_records"] += 1
            continue
        if external_id in seen_ids:
            # Duplicates are reported, never auto-merged ("last wins" is banned).
            report["duplicate_ids"] += 1
            report["invalid_records"] += 1
            continue
        seen_ids.add(external_id)

        stock = item.get("stock_status")
        if stock is not None and str(stock).strip() != "":
            if str(stock).strip() not in KNOWN_STOCK_STATUSES:
                report["unknown_stock_status"] += 1
                report["invalid_records"] += 1
                continue
            stock_status = str(stock).strip()
        else:
            stock_status = None

        if stock_status is not None and _label_conflicts(
            stock_status, item.get("status_label")
        ):
            report["invalid_records"] += 1
            continue

        price_html = item.get("price_html")
        if price_html is None or str(price_html).strip() == "":
            # Missing price_html: optional until Phase 2 (whitespace too).
            price_buy, price_sell = None, None
            price_ok = True
        elif 'ppl-price-sale' in str(price_html) or 'ppl-price-original' in str(
            price_html
        ):
            # Sectioned format: BOTH sections must be present exactly once
            # and each must validate; buy must be strictly below sell.
            try:
                price_buy, price_sell = extract_price_range(str(price_html))
            except (ValueError, TypeError):
                price_buy, price_sell = None, None
            price_ok = (
                price_buy is not None
                and price_sell is not None
                and price_buy < price_sell
            )
        else:
            # Legacy single-price format (no section markers): the one amount
            # is the customer-facing selling price; there is no buy price.
            try:
                amount = parse_price(_strip_tags(str(price_html)))
            except PriceAmbiguity:
                amount = None
            except (ValueError, TypeError):
                amount = None
            if amount is None:
                price_ok = False
                price_buy, price_sell = None, None
            else:
                price_buy, price_sell = None, amount
                price_ok = True

        if not price_ok:
            report["invalid_records"] += 1
            continue

        name = item.get("name")
        records.append(
            {
                "external_id": external_id,
                "name": str(name).strip() if name is not None else "",
                "sku": str(item.get("sku", "") or "").strip(),
                "stock_status": stock_status,
                "price_buy": price_buy,
                "price_sell": price_sell,
            }
        )
        report["valid_records"] += 1

    if report["invalid_records"]:
        report["status"] = "PARTIAL"
    return records, report


def parse_shopisho_html(html):
    """Parse saved HTML and validate every ``mdProductData`` record.

    Returns ``(records, report)`` where ``records`` holds one dict per *valid*
    row (``external_id``, ``name``, ``sku``, ``stock_status``,
    ``price_buy``, ``price_sell``) and ``report`` holds counters only.

    ``price_buy`` is the integer Toman amount of the ``ppl-price-sale`` section
    (the lower, internal buying price). ``price_sell`` is the integer Toman
    amount of the ``ppl-price-original`` section (the customer-facing selling
    price). Both are ``None`` when ``price_html`` is missing, and each is
    validated independently against ``parse_price``.

    ``status`` is ``SUCCESS`` (all valid), ``PARTIAL`` (some rows skipped) or
    ``FAILED`` (the block itself is missing/unparseable). Top-level failures
    raise instead of returning a report, so the caller can exit non-zero.
    """
    raw_text = _extract_json_array(html)
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MdProductDataInvalid("mdProductData JSON is invalid") from exc
    return validate_product_records(payload)
