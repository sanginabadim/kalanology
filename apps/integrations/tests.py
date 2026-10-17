"""Phase 1 tests — offline Shopisho parser and dry-run command.

All fixtures are synthetic (see ``fixtures/shopisho_sample.html``); no real
Shopisho data, no network and no database writes are involved.
"""

from io import StringIO
import json
import unittest
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from apps.integrations.shopisho.normalizers import PriceAmbiguity, parse_price
from apps.integrations.shopisho.parser import (
    MdProductDataInvalid,
    MdProductDataNotFound,
    parse_shopisho_html,
)
from apps.suppliers.models import SupplierProduct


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
