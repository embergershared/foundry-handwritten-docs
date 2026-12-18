"""Local-only command line stages. Network adapters are intentionally not CLI switches.

Live recognition is the separate, opt-in `handwritten_docs.recognize` stage; this module
never imports it or any network client.
"""

import argparse
import json
import logging
from pathlib import Path

from pydantic import ValidationError
from pypdf.errors import PdfReadError

from .compare import write_comparison
from .config import DocumentSettings, SaveSettings, load_settings
from .document import build_document
from .export import export_pdf
from .models import Analysis, Review
from .pages import DocumentError
from .pdf import geometry, open_pdf
from .pipeline import analyze, create_review, protect_output
from .report import write_report
from .saves import backup_saves, restore_saves, review_from_saves
from .storage import file_hash, read_json, select_pages, write_json

LOGGER = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    stages = parser.add_subparsers(dest="stage", required=True)
    for name in ("inspect", "analyze", "review-report", "export"):
        command = stages.add_parser(name)
        command.add_argument("source", type=Path)
        command.add_argument("--output", type=Path, required=True)
        if name in ("inspect", "analyze"):
            command.add_argument("--pages", required=True)
        if name == "analyze":
            command.add_argument("--evidence", type=Path, required=True)
        if name in ("review-report", "export"):
            command.add_argument("--analysis", type=Path, required=True)
            command.add_argument("--review", type=Path)
        if name == "review-report":
            command.add_argument("--refresh-bindings", action="store_true")
            command.add_argument(
                "--document", type=Path, help="make review.json from the lines saved in the reader"
            )
    compare = stages.add_parser("compare")
    compare.add_argument("source", type=Path)
    compare.add_argument("--pages", required=True)
    compare.add_argument("--evidence", type=Path, action="append", required=True)
    compare.add_argument("--labels", type=Path, action="append")
    compare.add_argument("--output", type=Path, required=True)
    document = stages.add_parser("document")
    document.add_argument("source", type=Path)
    document.add_argument("--run", type=Path, action="append", required=True)
    document.add_argument("--title")
    document.add_argument("--use", action="append", metavar="PAGES=RUN")
    document.add_argument("--image-dpi", type=int)
    document.add_argument("--output", type=Path, required=True)
    backup = stages.add_parser("backup-saves")
    backup.add_argument("document", type=Path)
    backup.add_argument("--output", type=Path, required=True)
    restore = stages.add_parser("restore-saves")
    restore.add_argument("document", type=Path)
    restore.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.stage == "review-report" and args.document and (args.review or args.refresh_bindings):
        parser.error("--document makes review.json itself: give no --review or --refresh-bindings")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = load_settings(args.config)
        limit = settings.max_json_bytes
        if args.stage == "backup-saves":
            backup_saves(args.document, args.output, limit, SaveSettings())
            return 0
        if args.stage == "restore-saves":
            restore_saves(args.document, args.backup, limit, SaveSettings())
            return 0
        protect_output(args.source, args.output)
        if args.stage == "inspect":
            reader = open_pdf(args.source, settings)
            pages = select_pages(args.pages, len(reader.pages), settings.max_pages)
            write_json(
                args.output / "inventory.json",
                {
                    "source_sha256": file_hash(args.source),
                    "page_count": len(reader.pages),
                    "selected": [geometry(reader, p).model_dump() for p in pages],
                    "cloud_processing": False,
                },
            )
        elif args.stage == "compare":
            write_comparison(
                args.source, args.evidence, args.output, args.pages, settings, args.labels
            )
        elif args.stage == "document":
            build_document(
                args.source,
                args.run,
                args.output,
                settings,
                DocumentSettings(image_dpi=args.image_dpi),
                args.title,
                args.use,
            )
        elif args.stage == "analyze":
            result = analyze(args.source, args.evidence, args.output, args.pages, settings)
            write_json(args.output / "analysis.json", result)
        else:
            result = Analysis.model_validate(read_json(args.analysis, limit))
            if args.stage == "review-report" and args.document:
                review_from_saves(args.source, result, args.document, args.output, settings)
            review_path = args.review or args.output / "review.json"
            previous = (
                Review.model_validate(read_json(review_path, limit))
                if review_path.exists()
                else None
            )
            if args.stage == "export":
                if previous is None:
                    raise ValueError(
                        "export requires review.json, even when all decisions are pending"
                    )
                export_pdf(args.source, result, previous, args.output, settings)
                write_report(
                    args.source,
                    result,
                    previous,
                    args.output,
                    settings,
                    exported=args.output / "replacement.pdf",
                )
            else:
                review = (
                    create_review(args.source, result, args.output, settings, previous)
                    if previous is None or args.refresh_bindings
                    else previous
                )
                write_report(args.source, result, review, args.output, settings)
        LOGGER.info("Local %s stage completed", args.stage)
        return 0
    except DocumentError as error:
        # Its messages hold page numbers and short run IDs only.
        LOGGER.error("Stage failed: %s", error)
        return 1
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ValidationError,
        PdfReadError,
        json.JSONDecodeError,
    ) as error:
        # Do not log service/document strings, local filenames, or identifiers.
        LOGGER.error(
            "Stage failed (%s); inspect inputs and configured limits", type(error).__name__
        )
        return 1
