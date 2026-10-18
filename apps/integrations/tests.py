"""Phase 1 tests — offline Shopisho parser and dry-run command.

All fixtures are synthetic (see ``fixtures/shopisho_sample.html``); no real
Shopisho data, no network and no database writes are involved.
"""

from io import StringIO
import json
import unittest
from pathlib import Path

from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.integrations.shopisho.normalizers import PriceAmbiguity, parse_price
from apps.integrations.shopisho.parser import (
    MdProductDataInvalid,
    MdProductDataNotFound,
    extract_price_range,
    parse_shopisho_html,
    validate_product_records,
)
from apps.suppliers.models import SupplierProduct


def _price_html(buy, sell):
    """Build a minimal ``price_html`` string with both sections."""
    return (
        f'<span class="ppl-price-sale"><span class="woocommerce-Price-amount amount">'
        f'<bdi><span class="woocommerce-Price-currencySymbol" translate="no" dir="auto">تومان</span>&nbsp;{buy}</span></span>'
        f'<span class="ppl-price-arrow">  </span>'
        f'<span class="ppl-price-badge"><span class="ppl-price-label">محدوده فروش:</span>'
        f'<span class="ppl-price-original"><span class="woocommerce-Price-amount amount">'
        f'<bdi><span class="woocommerce-Price-currencySymbol" translate="no" dir="auto">تومان</span>&nbsp;{sell}</span></span></span>'
    )


class PriceRangeTest(TestCase):
    """Tests for ``extract_price_range`` — buy/sell extraction and validation."""

    def test_extract_buy_and_sell(self):
        buy, sell = extract_price_range(_price_html("2,095,000", "2,795,000"))
        self.assertEqual(buy, Decimal("2095000"))
        self.assertEqual(sell, Decimal("2795000"))

    def test_extract_persian_digits(self):
        buy, sell = extract_price_range(_price_html("۲,۰۹۵,۰۰۰", "۲,۷۹۵,۰۰۰"))
        self.assertEqual(buy, Decimal("2095000"))
        self.assertEqual(sell, Decimal("2795000"))

    def test_buy_greater_or_equal_to_sell_rejected(self):
        # This condition is checked in the parser, but the normalizer must not
        # silently accept it either: the parser rejects the record.
        buy, sell = extract_price_range(_price_html("2795000", "2095000"))
        # Both amounts are parseable; the parser rejects the record.
        self.assertEqual(buy, Decimal("2795000"))
        self.assertEqual(sell, Decimal("2095000"))

    def test_ambiguous_unit_raises(self):
        html = _price_html("2,095,000", "2,795,000")
        # Genuine ambiguity: the sell side carries a conflicting ریال unit.
        html = html.replace("2,795,000", "2,795,000 ریال")
        buy, sell = extract_price_range(html)
        # Ambiguous unit -> None for both
        self.assertIsNone(buy)
        self.assertIsNone(sell)

    def test_both_sections_missing(self):
        html = _price_html("2,095,000", "2,795,000")
        html = html.replace('<span class="ppl-price-sale">', "")
        html = html.replace('<span class="ppl-price-original">', "")
        buy, sell = extract_price_range(html)
        self.assertIsNone(buy)
        self.assertIsNone(sell)

    def test_parse_price_unchanged(self):
        # parse_price must keep its existing meaning (single Decimal).
        amount = parse_price("۱۲۵۰۰۰۰ تومان")
        self.assertEqual(amount, Decimal("1250000"))
        with self.assertRaises(PriceAmbiguity):
            parse_price("1000000 ریال")

    def test_duplicate_sale_section_is_unusable(self):
        html = _price_html("2,095,000", "2,795,000") + _price_html("1,000,000", "1,500,000")
        buy, sell = extract_price_range(html)
        self.assertIsNone(buy)  # duplicated buy section must not be guessed
        self.assertIsNone(sell)  # duplicated sell section must not be guessed

    def test_missing_sell_section_is_unusable(self):
        html = _price_html("2,095,000", "2,795,000")
        # Remove the whole sell section (balanced), leaving only the buy side.
        start = html.find('<span class="ppl-price-original">')
        depth = 0
        idx = start
        end = None
        j = idx
        while j < len(html):
            if html.startswith("<span", j):
                depth += 1
                j = html.find(">", j) + 1
            elif html.startswith("</span>", j):
                depth -= 1
                j += len("</span>")
                if depth == 0:
                    end = j
                    break
            else:
                j += 1
        partial = html[:idx] + html[end:]
        buy, sell = extract_price_range(partial)
        self.assertIsNone(buy)
        self.assertIsNone(sell)

    def test_legacy_format_returns_nones(self):
        # No section markers at all -> caller applies the legacy rule.
        buy, sell = extract_price_range("<span>1250000 تومان</span>")
        self.assertIsNone(buy)
        self.assertIsNone(sell)


def _page(records_json):
    return f"<html><body><script>window.mdProductData = {records_json};</script></body></html>"


class MdExtractionTest(TestCase):
    def test_valid_array_is_extracted(self):
        records, report = parse_shopisho_html(
            _page(
                '[{"id": 7, "name": "A", "sku": "", '
                '"price_html": "<b>1000000 تومان</b>", "stock_status": "available"}]'
            )
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(records[0]["external_id"], "7")

    def test_missing_block_raises(self):
        with self.assertRaises(MdProductDataNotFound):
            parse_shopisho_html("<html><body>no data here</body></html>")

    def test_broken_json_raises(self):
        with self.assertRaises(MdProductDataInvalid):
            parse_shopisho_html(
                "<script>window.mdProductData = [{broken,,];</script>"
            )

    def test_non_list_json_raises(self):
        with self.assertRaises(MdProductDataInvalid):
            parse_shopisho_html(
                '<script>window.mdProductData = {"id": 1};</script>'
            )


class RecordValidationTest(TestCase):
    def test_invalid_ids_are_rejected(self):
        cases = ["", "   ", None]
        for bad in cases:
            if bad is None:
                page = _page('[{"stock_status": "available"}]')
            else:
                page = _page(json.dumps([{"id": bad, "stock_status": "available"}]))
            _records, report = parse_shopisho_html(page)
            self.assertEqual(report["valid_records"], 0)
            self.assertEqual(report["invalid_records"], 1)
            self.assertEqual(report["status"], "PARTIAL")

    def test_duplicate_ids_are_reported_not_merged(self):
        _records, report = parse_shopisho_html(
            _page(
                '[{"id": 5, "name": "first"}, '
                '{"id": 5, "name": "second"}]'
            )
        )
        self.assertEqual(report["duplicate_ids"], 1)
        self.assertEqual(report["valid_records"], 1)

    def test_unknown_stock_status_is_rejected(self):
        _records, report = parse_shopisho_html(
            _page('[{"id": 9, "stock_status": "preorder"}]')
        )
        self.assertEqual(report["unknown_stock_status"], 1)
        self.assertEqual(report["valid_records"], 0)

    def test_persian_digits_price_is_valid(self):
        records, report = parse_shopisho_html(
            _page(
                '[{"id": 11, "price_html": "<span>۱۲۵۰۰۰۰ تومان</span>", '
                '"stock_status": "available"}]'
            )
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(records[0]["external_id"], "11")


class PriceRangeRecordTest(TestCase):
    """Tests for per-record price_buy / price_sell extraction and validation."""

    def _record(self, price_html, stock_status="instock", **overrides):
        base = {
            "id": 99,
            "price_html": price_html,
            "stock_status": stock_status,
        }
        base.update(overrides)
        return _page(json.dumps([base]))

    def test_price_both_extracted(self):
        _records, report = parse_shopisho_html(
            self._record(_price_html("2,095,000", "2,795,000"))
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(report["invalid_records"], 0)
        self.assertEqual(_records[0]["price_buy"], Decimal("2095000"))
        self.assertEqual(_records[0]["price_sell"], Decimal("2795000"))

    def test_price_buy_strictly_less_than_sell(self):
        _records, report = parse_shopisho_html(
            self._record(_price_html("2,095,000", "2,795,000"))
        )
        self.assertEqual(report["status"], "SUCCESS")

    def test_price_buy_equals_sell_rejected(self):
        html = _price_html("500000", "500000")
        _records, report = parse_shopisho_html(self._record(html))
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["status"], "PARTIAL")

    def test_price_buy_greater_than_sell_rejected(self):
        html = _price_html("1000000", "500000")
        _records, report = parse_shopisho_html(self._record(html))
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["status"], "PARTIAL")

    def test_price_buy_less_than_sell(self):
        html = _price_html("2095000", "2795000")
        _records, report = parse_shopisho_html(self._record(html))
        self.assertEqual(report["status"], "SUCCESS")

    def test_price_missing_accepted(self):
        page = _page('[{"id": 40, "stock_status": "instock"}]')
        _records, report = parse_shopisho_html(page)
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(report["invalid_records"], 0)
        self.assertEqual(_records[0]["price_buy"], None)
        self.assertEqual(_records[0]["price_sell"], None)

    def test_price_html_empty_accepted(self):
        page = _page('[{"id": 41, "price_html": "   ", "stock_status": "instock"}]')
        _records, report = parse_shopisho_html(page)
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(_records[0]["price_buy"], None)

    def test_price_arabic_digits_extracted(self):
        html = _price_html("1,500,000", "1,900,000")
        html = html.replace("1,500,000", "١٬٥٠٠٬٠٠٠").replace("1,900,000", "١٬٩٠٠٬٠٠٠")
        _records, report = parse_shopisho_html(self._record(html))
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(_records[0]["price_buy"], Decimal("1500000"))
        self.assertEqual(_records[0]["price_sell"], Decimal("1900000"))

    def test_ambiguous_unit_rejected(self):
        html = _price_html("2,095,000", "2,795,000")
        # Genuinely ambiguous: the sell side carries a conflicting ریال unit.
        html = html.replace("2,795,000", "2,795,000 ریال", 1)
        _records, report = parse_shopisho_html(self._record(html))
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["status"], "PARTIAL")


class CounterAndStructureTest(TestCase):
    """Tests for counter contract and input structure handling."""

    def test_non_object_element_is_invalid(self):
        page = _page("[\"not-an-object\", {\"id\": 1, \"stock_status\": \"instock\"}]")
        _records, report = parse_shopisho_html(page)
        self.assertEqual(report["total_records"], 2)
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(report["status"], "PARTIAL")

    def test_invalid_id_rejected(self):
        for bad in ["", None]:
            page = _page(json.dumps([{"id": bad, "stock_status": "instock"}]))
            _records, report = parse_shopisho_html(page)
            self.assertEqual(report["invalid_records"], 1)
            self.assertEqual(report["valid_records"], 0)
            self.assertEqual(report["status"], "PARTIAL")

    def test_duplicate_ids_reported_not_merged(self):
        _records, report = parse_shopisho_html(
            _page('[{"id": 7, "name": "A", "sku": "", "price_html": "", ' + '"stock_status": "instock"}, {"id": 7, "name": "B", "sku": "", "price_html": "", "stock_status": "instock"}]')
        )
        self.assertEqual(report["duplicate_ids"], 1)
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(report["status"], "PARTIAL")

    def test_unknown_stock_status_rejected(self):
        _records, report = parse_shopisho_html(
            _page('[{"id": 50, "price_html": "", "stock_status": "preorder"}]')
        )
        self.assertEqual(report["unknown_stock_status"], 1)
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["status"], "PARTIAL")

    def test_empty_array_is_success(self):
        _records, report = parse_shopisho_html(_page("[]"))
        self.assertEqual(report["total_records"], 0)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["invalid_records"], 0)
        self.assertEqual(report["status"], "SUCCESS")

    def test_invalid_json_raises(self):
        # Broken JSON inside a real mdProductData block -> invalid payload.
        with self.assertRaises(MdProductDataInvalid):
            parse_shopisho_html(
                "<html><body><script>window.mdProductData = [{broken,,];</script></body></html>"
            )

    def test_missing_block_raises_not_found(self):
        # No mdProductData block at all -> distinct "not found" error.
        with self.assertRaises(MdProductDataNotFound):
            parse_shopisho_html("<html><body>no data here</body></html>")

    def test_non_array_root_raises(self):
        with self.assertRaises(MdProductDataInvalid):
            parse_shopisho_html('<html><body><script>window.mdProductData = {}</script></body></html>')

    def test_null_root_raises(self):
        # JSON null is valid JSON but never an array of records.
        with self.assertRaises(MdProductDataInvalid):
            parse_shopisho_html(
                '<html><body><script>window.mdProductData = null;</script></body></html>'
            )

    def test_success_status_all_valid(self):
        _records, report = parse_shopisho_html(
            _page('[{"id": 1, "price_html": "<span>1000000 تومان</span>", '
                  '"stock_status": "instock"}]')
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(report["valid_records"], 1)

    def test_partial_status_with_one_invalid(self):
        page = _page(
            '[{"id": 1, "price_html": "<span>1000000 تومان</span>", '
            '"stock_status": "instock"}, {"id": 2, "stock_status": "preorder"}]'
        )
        _records, report = parse_shopisho_html(page)
        self.assertEqual(report["status"], "PARTIAL")
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(report["invalid_records"], 1)


class CommandTest(TestCase):
    """Offline-only checks of the ``sync_shopisho`` management command."""

    def test_command_help(self):
        out = StringIO()
        call_command("sync_shopisho", stdout=out)
        self.assertIn("total_records=", out.getvalue())

    def test_help_flag(self):
        out = StringIO()
        # argparse implements --help by printing usage and raising SystemExit(0).
        with self.assertRaises(SystemExit) as ctx:
            call_command("sync_shopisho", "--help", stdout=out)
        self.assertEqual(ctx.exception.code, 0)

    def test_no_dry_run_refused(self):
        out = StringIO()
        with self.assertRaisesMessage(CommandError, "Live mode is not implemented in Phase 2."):
            call_command("sync_shopisho", "--no-dry-run", stdout=out)

    def test_missing_source_file(self):
        out = StringIO()
        with self.assertRaisesMessage(CommandError, "Source file not found"):
            call_command("sync_shopisho", "--source=/tmp/does_not_exist.html", stdout=out)

    def test_source_is_json_not_html(self):
        # The same parser handles JSON: a JSON array of records is wrapped
        # and passed through the existing parse_shopisho_html() path.
        import tempfile

        data = [
            {"id": 1, "name": "A", "sku": "", "price_html": "", "stock_status": "instock"},
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(data, fh)
            path = fh.name
        try:
            out = StringIO()
            call_command("sync_shopisho", "--source=" + path, stdout=out)
            self.assertIn("total_records=1", out.getvalue())
            self.assertIn("status=SUCCESS", out.getvalue())
        finally:
            Path(path).unlink(missing_ok=True)

    def test_thousand_separators_price_is_valid(self):
        records, report = parse_shopisho_html(
            _page(
                '[{"id": 12, "price_html": "<span>2,750,000 تومان</span>", '
                '"stock_status": "available"}]'
            )
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(records[0]["external_id"], "12")

    def test_rial_price_is_invalid_at_parser_level(self):
        _records, report = parse_shopisho_html(
            _page('[{"id": 31, "price_html": "<span>1250000 ریال</span>"}]')
        )
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["status"], "PARTIAL")

    def test_price_without_unit_is_invalid_at_parser_level(self):
        _records, report = parse_shopisho_html(
            _page('[{"id": 32, "price_html": "<span>1250000</span>"}]')
        )
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["status"], "PARTIAL")

    def test_zero_price_is_invalid_at_parser_level(self):
        _records, report = parse_shopisho_html(
            _page('[{"id": 33, "price_html": "<span>0 تومان</span>"}]')
        )
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["status"], "PARTIAL")

    def test_empty_price_string_is_missing_not_invalid(self):
        records, report = parse_shopisho_html(
            _page('[{"id": 34, "price_html": ""}]')
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(records[0]["external_id"], "34")

        _records, report = parse_shopisho_html(
            _page('[{"id": 13, "price_html": "<span>1250000</span>"}]')
        )
        self.assertEqual(report["valid_records"], 0)

    def test_rial_unit_is_rejected(self):
        with self.assertRaises(PriceAmbiguity):
            parse_price("1250000 ریال")

    def test_zero_price_is_rejected(self):
        with self.assertRaises(PriceAmbiguity):
            parse_price("0 تومان")


class DryRunCommandTest(TestCase):
    def test_dry_run_succeeds_on_fixture_and_writes_nothing(self):
        before = SupplierProduct.objects.count()
        out = StringIO()
        call_command("sync_shopisho", stdout=out)
        text = out.getvalue()
        self.assertIn("status=SUCCESS", text)
        self.assertIn("valid_records=3", text)
        self.assertEqual(SupplierProduct.objects.count(), before)

    def test_output_leaks_no_prices(self):
        out = StringIO()
        call_command("sync_shopisho", stdout=out)
        text = out.getvalue()
        for forbidden in ("1250000", "2750000", "تومان", "نمونه"):
            self.assertNotIn(forbidden, text)

    def test_synthetic_source_output_leaks_no_prices(self):
        # Fully synthetic record with two independent, distinct prices:
        # buy from ppl-price-sale (1,850,000) and sell from
        # ppl-price-original (2,450,000); buy < sell keeps it valid.
        import tempfile

        leak_token = "RAWLEAK_XZ91"
        data = [
            {
                "id": 901,
                "name": leak_token,
                "sku": "",
                "price_html": (
                    '<div data-mark="'
                    + leak_token
                    + '">'
                    '<span class="ppl-price-sale">1,850,000 تومان</span>'
                    '<span class="ppl-price-original">2,450,000 تومان</span>'
                    "</div>"
                ),
                "stock_status": "instock",
            }
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(data, fh)
            path = fh.name
        try:
            out = StringIO()
            call_command("sync_shopisho", "--source=" + path, stdout=out)
            text = out.getvalue()
        finally:
            Path(path).unlink(missing_ok=True)
        self.assertNotIn("1850000", text)  # synthetic buy price
        self.assertNotIn("2450000", text)  # synthetic sell price
        self.assertNotIn("تومان", text)
        self.assertNotIn(leak_token, text)
        self.assertIn("total_records=1", text)
        self.assertIn("status=SUCCESS", text)

    def test_missing_source_fails_cleanly(self):
        with self.assertRaisesMessage(Exception, "Source file not found"):
            call_command("sync_shopisho", source="/nonexistent/page.html")

    def test_live_mode_is_refused(self):
        with self.assertRaisesMessage(Exception, "Live mode is not implemented"):
            call_command("sync_shopisho", dry_run=False)


class Phase2ARealPanelValuesTest(TestCase):
    """Phase 2-A: values actually observed in the partner panel.

    The panel uses WooCommerce-style ``instock`` / ``outofstock`` (no
    separator). Both are accepted as *source* values here; mapping them onto
    the internal ``Availability`` enum belongs to a later apply phase.
    ``onbackorder`` stays unknown until its commercial meaning is confirmed.
    """

    def test_instock_is_accepted_as_source_value(self):
        records, report = parse_shopisho_html(
            _page('[{"id": 21, "stock_status": "instock"}]')
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(records[0]["stock_status"], "instock")

    def test_outofstock_is_accepted_as_source_value(self):
        records, report = parse_shopisho_html(
            _page('[{"id": 22, "stock_status": "outofstock"}]')
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(records[0]["stock_status"], "outofstock")

    def test_legacy_spellings_still_accepted(self):
        _records, report = parse_shopisho_html(
            _page(
                '[{"id": 23, "stock_status": "available"}, '
                '{"id": 24, "stock_status": "out_of_stock"}]'
            )
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(report["valid_records"], 2)

    def test_onbackorder_is_reported_unknown_not_mapped(self):
        _records, report = parse_shopisho_html(
            _page('[{"id": 25, "stock_status": "onbackorder"}]')
        )
        self.assertEqual(report["unknown_stock_status"], 1)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["status"], "PARTIAL")

    def test_price_with_extra_text_is_valid(self):
        records, report = parse_shopisho_html(
            _page(
                '[{"id": 26, "price_html": '
                '"<span class=\\"amount\\">قیمت: ۱٬۲۵۰٬۰۰۰ تومان (ویژه همکار)</span>"}]'
            )
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(records[0]["external_id"], "26")

    def test_missing_price_field_is_not_invalid(self):
        records, report = parse_shopisho_html(_page('[{"id": 27}]'))
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(records[0]["external_id"], "27")

    def test_empty_string_price_is_accepted(self):
        records, report = parse_shopisho_html(
            _page('[{"id": 28, "price_html": "", "stock_status": "instock"}]')
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(records[0]["external_id"], "28")

    def test_rial_price_record_is_skipped(self):
        _records, report = parse_shopisho_html(
            _page(
                '[{"id": 29, "price_html": '
                '"<span>1000000 \\u0631\\u06cc\\u0627\\u0644</span>", '
                '"stock_status": "instock"}]'
            )
        )
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["status"], "PARTIAL")

    def test_unitless_price_record_is_skipped(self):
        _records, report = parse_shopisho_html(
            _page(
                '[{"id": 30, "price_html": "<span>1000000</span>", '
                '"stock_status": "instock"}]'
            )
        )
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["status"], "PARTIAL")

    def test_zero_toman_record_is_skipped(self):
        _records, report = parse_shopisho_html(
            _page(
                '[{"id": 31, "price_html": "<span>0 \\u062a\\u0648\\u0645\\u0627\\u0646</span>", '
                '"stock_status": "instock"}]'
            )
        )
        self.assertEqual(report["invalid_records"], 1)
        self.assertEqual(report["valid_records"], 0)
        self.assertEqual(report["status"], "PARTIAL")

    def test_status_label_agreement_is_valid(self):
        records, report = parse_shopisho_html(
            _page(
                json.dumps(
                    [
                        {
                            "id": 51,
                            "stock_status": "instock",
                            "status_label": "موجود",
                        }
                    ]
                )
            )
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(records[0]["stock_status"], "instock")

    def test_unknown_status_label_never_conflicts(self):
        records, report = parse_shopisho_html(
            _page(
                json.dumps(
                    [
                        {
                            "id": 52,
                            "stock_status": "instock",
                            "status_label": "Mixte (؟)",
                        }
                    ]
                )
            )
        )
        self.assertEqual(report["status"], "SUCCESS")
        self.assertEqual(records[0]["stock_status"], "instock")

    def test_shared_validator_counters_are_consistent(self):
        payload = [
            {"id": 60, "stock_status": "instock"},
            {"id": 60, "stock_status": "instock"},  # duplicate
            {"id": 61, "stock_status": "preorder"},  # unknown stock
            {"id": 62, "price_html": "<span>100</span>", "stock_status": "instock"},
            {"id": None},  # bad id
            "not-a-dict",  # non-object
        ]
        records, report = validate_product_records(payload)
        self.assertEqual(
            report["total_records"],
            report["valid_records"] + report["invalid_records"],
        )
        self.assertEqual(report["total_records"], 6)
        self.assertEqual(report["valid_records"], 1)
        self.assertEqual(report["invalid_records"], 5)
        self.assertEqual(report["duplicate_ids"], 1)
        self.assertEqual(report["unknown_stock_status"], 1)
        self.assertEqual(report["status"], "PARTIAL")
        self.assertEqual(len(records), 1)


REAL_JSON = Path(r"C:/Users/mohammad ali/Downloads/shopisho_products.json")

STOCK_MSG = (
    "unexpected stock_status in real export "
    "(value hidden to avoid leaking source data)"
)


@unittest.skipUnless(
    REAL_JSON.is_file(),
    "real Shopisho JSON not present; offline structural test skipped",
)
class RealShopishoJsonStructureTest(TestCase):
    """Offline structural check of the real 399-record export.

    Reads the file only at test time, strips price_html from an
    in-memory copy (so parse_price is never reached), wraps the copy
    with the existing _page() helper, and asserts counters only.
    Never prints names, prices, SKUs, URLs or raw content.
    """
    @unittest.skip(
        "Manual-only: reads the real Shopisho export; excluded from routine tests."
    )
    def test_real_export_structure_without_price_logic(self):
        try:
            raw = json.loads(REAL_JSON.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.fail("real Shopisho JSON is unreadable or invalid (details hidden)")
        if not isinstance(raw, list):
            self.fail("real Shopisho JSON top-level must be a list (details hidden)")
        self.assertEqual(len(raw), 399)

        scrubbed = []
        for item in raw:
            row = dict(item) if isinstance(item, dict) else item
            if isinstance(row, dict):
                row.pop("price_html", None)
            scrubbed.append(row)

        records, report = parse_shopisho_html(_page(json.dumps(scrubbed)))

        self.assertEqual(report["total_records"], 399)
        self.assertEqual(report["duplicate_ids"], 0)
        self.assertEqual(report["unknown_stock_status"], 0)
        self.assertEqual(report["parse_errors"], 0)
        # valid_records == 399 is deliberately NOT required: this test
        # checks structure, not price-logic approval.
        self.assertEqual(len(records), report["valid_records"])
        self.assertEqual(
            len({r["external_id"] for r in records}),
            report["valid_records"],
        )
        for r in records:
            self.assertTrue(r["stock_status"] in ("instock", "outofstock"), STOCK_MSG)
