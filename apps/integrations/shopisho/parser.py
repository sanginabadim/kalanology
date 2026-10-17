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


def parse_shopisho_html(html):
    """Parse saved HTML and validate every ``mdProductData`` record.

    Returns ``(records, report)`` where ``records`` holds one dict per *valid*
    row (``external_id``, ``name``, ``sku``, ``stock_status``) and ``report``
    holds counters only — never prices or raw texts::

        total_records / valid_records / invalid_records / duplicate_ids /
        unknown_stock_status / parse_errors / status

    ``status`` is ``SUCCESS`` (all valid), ``PARTIAL`` (some rows skipped) or
    ``FAILED`` (the block itself is missing/unparseable). Top-level failures
    raise instead of returning a report, so the caller can exit non-zero.
    """
    raw_text = _extract_json_array(html)
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise MdProductDataInvalid("mdProductData JSON is invalid") from exc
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

        price_text = item.get("price_html")
        if price_text is None or str(price_text).strip() == "":
            price_ok = True
        else:
            try:
                parse_price(_strip_tags(price_text))
            except PriceAmbiguity:
                report["invalid_records"] += 1
                continue
            price_ok = True

        if price_ok:
            name = item.get("name")
            records.append(
                {
                    "external_id": external_id,
                    "name": str(name).strip() if name is not None else "",
                    "sku": str(item.get("sku", "") or "").strip(),
                    "stock_status": stock_status,
                }
            )
            report["valid_records"] += 1

    if report["invalid_records"]:
        report["status"] = "PARTIAL"
    return records, report
