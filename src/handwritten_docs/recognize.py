"""Opt-in live recognition: the only module that builds network clients.

Renders approved pages, runs Document Intelligence layout and the vision model on them, and
writes schema-version-1 `evidence.json` for the offline `analyze` stage. Every page's
`local_review` is written unattested: only a person who inspected the page can attest it.
"""

import argparse
import asyncio
import hashlib
import io
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

from azure.ai.documentintelligence.aio import DocumentIntelligenceClient
from azure.core.exceptions import AzureError
from azure.core.pipeline.transport import AsyncioRequestsTransport
from azure.identity.aio import AzureCliCredential, get_bearer_token_provider
from openai import (
    APIStatusError,
    AsyncAzureOpenAI,
    ContentFilterFinishReasonError,
    LengthFinishReasonError,
    OpenAIError,
)
from PIL import Image
from pydantic import ValidationError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .config import ServiceSettings, Settings, load_service_settings, load_settings
from .extraction import parse_di
from .models import Box, Geometry, VisionResult, Word
from .pdf import geometry, open_pdf, render
from .pipeline import protect_output
from .services import (
    PROMPT,
    PROMPT_VERSION,
    DocumentIntelligence,
    FoundryVision,
    RecognitionAuthorization,
)
from .storage import digest, file_hash, read_json, select_pages, write_json

LOGGER = logging.getLogger(__name__)
DI_MODEL = "prebuilt-layout"
COGNITIVE_SERVICES_SCOPE = "https://cognitiveservices.azure.com/.default"
UNATTESTED = {"reviewer": "", "protection_complete": False, "ocr_complete": False, "protected": []}
# Their INFO records include request URLs, i.e. the service endpoints.
SDK_LOGGERS = ("azure", "httpx", "httpcore", "openai")
# The service answered: the outcome is known, so a later deliberate rerun may submit again.
KNOWN_OUTCOME = (
    APIStatusError,
    LengthFinishReasonError,
    ContentFilterFinishReasonError,
    ValueError,
)

Clients = tuple[Any, Any]
ClientFactory = Callable[[ServiceSettings, Settings], AbstractAsyncContextManager[Clients]]


@asynccontextmanager
async def open_clients(service: ServiceSettings, settings: Settings) -> AsyncIterator[Clients]:
    """Entra-only clients with no automatic resubmission; closed when the run ends."""
    credential = AzureCliCredential(tenant_id=service.tenant_id)
    try:
        di_client = DocumentIntelligenceClient(
            service.di_endpoint,
            credential,
            api_version=settings.di_api_version,
            # azure-core's requests-based async transport: no aiohttp dependency.
            transport=AsyncioRequestsTransport(),
            retry_total=0,
        )
        openai_client = AsyncAzureOpenAI(
            azure_endpoint=service.openai_endpoint,
            azure_ad_token_provider=get_bearer_token_provider(
                credential, COGNITIVE_SERVICES_SCOPE
            ),
            api_version=service.openai_api_version,
            max_retries=0,
        )
        async with di_client, openai_client:
            yield di_client, openai_client
    finally:
        await credential.close()


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def crop_regions(words: list[Word], geom: Geometry, margin: float, limit: int) -> list[Box]:
    """Merge handwritten DI words, padded with context, into deterministic display-space crops."""
    regions: list[Box] = []
    for word in sorted((w for w in words if w.handwritten), key=lambda w: (w.box.y0, w.box.x0)):
        box = Box(
            x0=max(0.0, word.box.x0 - margin),
            y0=max(0.0, word.box.y0 - margin),
            x1=min(geom.width, word.box.x1 + margin),
            y1=min(geom.height, word.box.y1 + margin),
        )
        merged = True
        while merged:
            merged = False
            for region in regions:
                if region.overlaps(box):
                    regions.remove(region)
                    box = Box(
                        x0=min(box.x0, region.x0),
                        y0=min(box.y0, region.y0),
                        x1=max(box.x1, region.x1),
                        y1=max(box.y1, region.y1),
                    )
                    merged = True
                    break
        regions.append(box)
    if len(regions) > limit:
        raise ValueError(
            "handwriting regions exceed max_crops_per_page; select fewer pages or raise the limit"
        )
    return sorted(regions, key=lambda b: (b.y0, b.x0))


def image_scale(geom: Geometry, size: tuple[int, int]) -> tuple[float, float]:
    """Overview pixels per display point; the rendered page is display-oriented."""
    return size[0] / geom.width, size[1] / geom.height


def to_pixels(box: Box, scale: tuple[float, float]) -> dict[str, float]:
    sx, sy = scale
    return {
        "x0": round(box.x0 * sx, 1),
        "y0": round(box.y0 * sy, 1),
        "x1": round(box.x1 * sx, 1),
        "y1": round(box.y1 * sy, 1),
    }


def to_display(box: Box, scale: tuple[float, float]) -> Box:
    sx, sy = scale
    return Box(x0=box.x0 / sx, y0=box.y0 / sy, x1=box.x1 / sx, y1=box.y1 / sy)


def in_display_points(vision: VisionResult, scale: tuple[float, float]) -> VisionResult:
    """The model answers in overview pixels (it ignores points); evidence uses display points.

    Boxes are only rescaled, never clamped: one outside the page still fails in `analyze`.
    """
    return vision.model_copy(
        update={
            "proposals": [
                p.model_copy(update={"box": to_display(p.box, scale)}) for p in vision.proposals
            ],
            "protected": [to_display(box, scale) for box in vision.protected],
        }
    )


def vision_context(
    geom: Geometry, size: tuple[int, int], regions: list[Box], words: list[Word]
) -> dict[str, Any]:
    """Geometry only: DI text is withheld so the two transcriptions stay independent."""
    scale = image_scale(geom, size)
    return {
        "coordinates": "page overview image pixels, top-left origin",
        "image_width": size[0],
        "image_height": size[1],
        "crops": [to_pixels(region, scale) for region in regions],
        "handwriting_word_boxes": [to_pixels(w.box, scale) for w in words if w.handwritten],
    }


def authorize(
    grants: RecognitionAuthorization,
    service: ServiceSettings,
    source_sha256: str,
    pages: list[int],
) -> None:
    """Check every grant for every page before any client exists or any call is billed."""
    for number in pages:
        grants.document_intelligence.check(service.di_endpoint, source_sha256, number)
        grants.vision.check(service.openai_endpoint, source_sha256, number)


async def recognize_page(
    source: Path,
    reader: PdfReader,
    number: int,
    source_sha256: str,
    settings: Settings,
    service: ServiceSettings,
    grants: RecognitionAuthorization,
    clients: Clients,
    work: Path,
) -> dict[str, Any]:
    """One page: reuse a completed result, else DI layout then vision, saved before returning."""
    geom = geometry(reader, number)
    # The recognition image may be finer than the analysis raster; DI and vision coordinates
    # are scaled by page size, so the analysis stage is unaffected.
    image = render(source, geom, settings.model_copy(update={"dpi": service.render_dpi}))
    try:
        page_png = png_bytes(image)
        key = digest(
            [
                source_sha256,
                number,
                hashlib.sha256(page_png).hexdigest(),
                settings.di_api_version,
                DI_MODEL,
                service.render_dpi,
                sorted(service.di_features),
                digest(PROMPT),
                PROMPT_VERSION,
                service.vision_deployment,
                service.openai_api_version,
                service.max_crops_per_page,
                service.crop_margin_points,
            ]
        )
        result_path = work / f"page-{number}.json"
        if result_path.exists():
            saved = read_json(result_path, settings.max_json_bytes)
            if saved.get("key") != key:
                raise ValueError(
                    "recognition result belongs to another request; use a new output directory"
                )
            LOGGER.info("Page %d reused from a completed recognition; no service call", number)
            return saved | {"reused": True}
        marker = work / f"page-{number}-vision-submission.json"
        if marker.exists():
            raise ValueError(
                "vision outcome unknown for this page; check service usage, then delete the "
                "submission marker deliberately before retrying"
            )
        di_client, openai_client = clients
        started = time.monotonic()
        raw = await DocumentIntelligence(
            di_client,
            grants.document_intelligence,
            service.di_endpoint,
            source_sha256,
            number,
            service.di_features,
        ).recognize(page_png, work / f"page-{number}-di-operation.json")
        words = parse_di(raw, geom)
        regions = crop_regions(words, geom, service.crop_margin_points, service.max_crops_per_page)
        scale = image_scale(geom, image.size)
        crops = []
        for index, region in enumerate(regions, start=1):
            box = to_pixels(region, scale)
            label = f"crop {index} of {len(regions)}: overview pixel box " + ",".join(
                f"{box[k]:.1f}" for k in ("x0", "y0", "x1", "y1")
            )
            crops.append((label, png_bytes(image.crop(geom.pixels(region, image.size)))))
        vision_adapter = FoundryVision(
            openai_client,
            grants.vision,
            service.openai_endpoint,
            source_sha256,
            number,
            service.vision_deployment,
        )
        write_json(marker, {"key": key, "status": "submitting"})
        try:
            vision = await vision_adapter.recognize(
                page_png, crops, vision_context(geom, image.size, regions, words)
            )
        except KNOWN_OUTCOME:
            # An error status, truncation, a content filter, a refusal or an invalid result.
            marker.unlink()
            raise
        vision = in_display_points(vision, scale)
        # Any other failure (connection loss, timeout, cancellation) keeps the marker.
        result = {
            "key": key,
            "seconds": round(time.monotonic() - started, 3),
            "di": raw,
            "vision": vision.model_dump(mode="json"),
        }
        write_json(result_path, result)
        marker.unlink()
        LOGGER.info("Page %d recognized in %.1f s", number, result["seconds"])
        return result | {"reused": False}
    finally:
        image.close()


async def recognize_pages(
    source: Path,
    pages: str,
    output: Path,
    settings: Settings,
    service: ServiceSettings,
    grants: RecognitionAuthorization,
    client_factory: ClientFactory = open_clients,
) -> dict[str, Any]:
    """Authorize everything first, then recognize pages one at a time and write evidence."""
    protect_output(source, output)
    if settings.prompt_version != PROMPT_VERSION:
        raise ValueError("configured prompt version differs from the vision adapter prompt")
    reader = open_pdf(source, settings)
    selected = select_pages(pages, len(reader.pages), settings.max_pages)
    source_sha256 = file_hash(source)
    authorize(grants, service, source_sha256, selected)
    work = output / "recognition"
    results: dict[int, dict[str, Any]] = {}
    async with client_factory(service, settings) as clients:
        for number in selected:
            results[number] = await recognize_page(
                source, reader, number, source_sha256, settings, service, grants, clients, work
            )
    usages = [results[n]["vision"]["usage"] for n in selected]
    evidence = {
        "schema_version": "1",
        "source_sha256": source_sha256,
        "provenance": {
            "mode": "live",
            "target_reference": {
                "document_intelligence": grants.document_intelligence.target_reference,
                "vision": grants.vision.target_reference,
            },
            "data_permission_reference": {
                "document_intelligence": grants.document_intelligence.data_permission_reference,
                "vision": grants.vision.data_permission_reference,
            },
            "recognition": {
                "profile": service.recognition_profile,
                "render_dpi": service.render_dpi,
                "di_features": sorted(service.di_features),
            },
            "document_intelligence": {"api_version": settings.di_api_version, "model": DI_MODEL},
            "vision": {
                "deployment": service.vision_deployment,
                "api_version": service.openai_api_version,
                "prompt_version": PROMPT_VERSION,
                "models": sorted({results[n]["vision"]["model"] for n in selected}),
            },
            "crops": {
                "max_per_page": service.max_crops_per_page,
                "margin_points": service.crop_margin_points,
            },
            "usage": {
                "pages": len(selected),
                "reused_pages": sum(1 for n in selected if results[n]["reused"]),
                "prompt_tokens": sum(u.get("prompt_tokens", 0) for u in usages),
                "completion_tokens": sum(u.get("completion_tokens", 0) for u in usages),
                "seconds": {str(n): results[n]["seconds"] for n in selected},
            },
            "limitations": "Unreviewed service output; local inspection is not attested",
        },
        "pages": [
            {
                "source_page": n,
                "di": results[n]["di"],
                "vision": results[n]["vision"],
                "local_review": dict(UNATTESTED),
            }
            for n in selected
        ],
    }
    write_json(output / "evidence.json", evidence)
    return evidence


def main(argv: list[str] | None = None, client_factory: ClientFactory = open_clients) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pages", required=True)
    parser.add_argument("--authorization", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for name in SDK_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        service = load_service_settings()
    except ValidationError:
        # Pydantic messages echo the input value, which may be an endpoint or tenant.
        LOGGER.error("Live recognition settings are invalid; check the environment values")
        return 1
    except ValueError as error:
        # The message lists only the missing variable names, never their values.
        LOGGER.error("%s", error)
        return 1
    try:
        settings = load_settings(args.config)
        grants = RecognitionAuthorization.model_validate(
            read_json(args.authorization, settings.max_json_bytes)
        )
        evidence = asyncio.run(
            recognize_pages(
                args.source, args.pages, args.output, settings, service, grants, client_factory
            )
        )
        LOGGER.info("Recognition wrote evidence for %d page(s)", len(evidence["pages"]))
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ValidationError,
        PdfReadError,
        json.JSONDecodeError,
        AzureError,
        OpenAIError,
    ) as error:
        # Never log service messages, endpoints, document text, file names or identifiers.
        status = getattr(error, "status_code", None)
        LOGGER.error(
            "Recognition failed (%s%s); inspect inputs, approval, sign-in and network access",
            type(error).__name__,
            f", HTTP {status}" if status else "",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
