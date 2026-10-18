"""Phase 1 dry-run: parse saved Shopisho HTML and report counters only.

Read-only by construction: this command never imports a model, never opens a
database cursor and never touches the network. ``--dry-run`` is the default
(and only) mode — there is no flag that enables writes.

Exit codes: 0 = SUCCESS (every record valid), 1 = PARTIAL/FAILED or bad input.
Counters are the *only* output; prices, names and raw texts are never printed.
"""

import json
import logging
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.integrations.shopisho.parser import (
    MdProductDataInvalid,
    MdProductDataNotFound,
    parse_shopisho_html,
    validate_product_records,
)

logger = logging.getLogger("integrations.shopisho.sync")

FIXTURE_NAME = "shopisho_sample.html"


def default_fixture_path():
    """Path of the bundled synthetic fixture (documented, not real data)."""
    return (
        Path(settings.BASE_DIR)
        / "apps"
        / "integrations"
        / "fixtures"
        / FIXTURE_NAME
    )


class Command(BaseCommand):
    help = (
        "Parse saved Shopisho HTML or JSON and print validity counters. "
        "Read-only: no database writes, no network, no credentials."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source",
            default=None,
            help=(
                "Path to a saved HTML or JSON file. Defaults to the bundled "
                "fixture for HTML; for JSON, supply the path to the file."
            ),
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            default=True,
            help="Read-only mode (default; the only mode in Phase 2).",
        )
        parser.add_argument(
            "--no-dry-run",
            action="store_false",
            dest="dry_run",
            help="Refused in Phase 2: live writes are not implemented.",
        )

    def handle(self, *args, **options):
        if not options["dry_run"]:
            raise CommandError("Live mode is not implemented in Phase 2.")
        started = time.monotonic()
        source = options["source"] or str(default_fixture_path())
        path = Path(source)
        if not path.is_file():
            raise CommandError(f"Source file not found: {path}")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise CommandError(f"Cannot read source file: {path}") from exc

        # --- format detection: try JSON first, fall back to HTML --------------
        _NOT_JSON = object()
        document = _NOT_JSON
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            document = _NOT_JSON

        if document is _NOT_JSON:
            # HTML path ---------------------------------------------------------
            try:
                html = raw.decode("utf-8")
            except UnicodeDecodeError:
                html = raw.decode("utf-8", errors="replace")

            try:
                _records, report = parse_shopisho_html(html)
            except (MdProductDataNotFound, MdProductDataInvalid) as exc:
                report = {
                    "total_records": 0,
                    "valid_records": 0,
                    "invalid_records": 0,
                    "duplicate_ids": 0,
                    "unknown_stock_status": 0,
                    "parse_errors": 1,
                    "status": "FAILED",
                }
                self._emit(report, started)
                raise CommandError(str(exc)) from exc
            self._emit(report, started)
            if report["status"] != "SUCCESS":
                raise CommandError(
                    f"Sync dry-run {report['status']}: see counters."
                )
            return report["status"]

        # --- JSON path: same validator/counters as the HTML path -------------
        if not isinstance(document, list):
            report = {
                "total_records": 0,
                "valid_records": 0,
                "invalid_records": 0,
                "duplicate_ids": 0,
                "unknown_stock_status": 0,
                "parse_errors": 1,
                "status": "FAILED",
            }
            self._emit(report, started)
            raise CommandError(
                "JSON root must be an array of records (details hidden)."
            )

        try:
            _records, report = validate_product_records(document)
        except MdProductDataInvalid as exc:
            report = {
                "total_records": 0,
                "valid_records": 0,
                "invalid_records": 0,
                "duplicate_ids": 0,
                "unknown_stock_status": 0,
                "parse_errors": 1,
                "status": "FAILED",
            }
            self._emit(report, started)
            raise CommandError(str(exc)) from exc
        self._emit(report, started)
        if report["status"] != "SUCCESS":
            raise CommandError(
                f"Sync dry-run {report['status']}: see counters."
            )
        return report["status"]

    def _emit(self, report, started):
        duration = round(time.monotonic() - started, 3)
        lines = [
            f"total_records={report['total_records']}",
            f"valid_records={report['valid_records']}",
            f"invalid_records={report['invalid_records']}",
            f"duplicate_ids={report['duplicate_ids']}",
            f"unknown_stock_status={report['unknown_stock_status']}",
            f"parse_errors={report['parse_errors']}",
            f"status={report['status']}",
            f"duration={duration}s",
        ]
        for line in lines:
            self.stdout.write(line)
        logger.info(
            "shopisho dry-run finished",
            extra={"report": {**report, "duration": duration}},
        )
