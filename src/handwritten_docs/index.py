"""Opt-in live knowledge indexing: embeds a document's records and pushes them to Search.

Builds the records offline (corpus.py: approved readings and printed text), then, once every
grant is checked, creates or updates the index, embeds what is new or changed (text with the
regional Azure OpenAI deployment, approved crops with Cohere Embed v5) and makes the index hold
exactly this document's current records. Never imported by the offline CLI.
"""

import argparse
import base64
import json
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, Literal, NamedTuple

import httpx
from azure.core.exceptions import AzureError, HttpResponseError
from azure.identity import AzureCliCredential, get_bearer_token_provider
from azure.search.documents import SearchClient
from azure.search.documents.indexes import SearchIndexClient
from openai import OpenAI, OpenAIError, RateLimitError
from pydantic import ValidationError
from pypdf.errors import PdfReadError

from .config import IndexSettings, Settings, load_index_settings, load_settings
from .corpus import CorpusRecord, build_corpus
from .models import Analysis, Record, Review
from .pipeline import protect_output
from .services import Authorization, retry_after_seconds
from .storage import digest, read_json, write_json

LOGGER = logging.getLogger(__name__)
COGNITIVE_SERVICES_SCOPE = "https://cognitiveservices.azure.com/.default"
# Their INFO records include request URLs, i.e. the service endpoints.
SDK_LOGGERS = ("azure", "httpx", "httpcore", "openai")
INDEX_VERSION = "knowledge-v1"
TEXT_PROFILE, IMAGE_PROFILE, TEXT_VECTORIZER = "text-profile", "image-profile", "text-vectorizer"


class GlobalAuthorization(Authorization):
    """Cohere Embed v5 runs as Global Standard: the grant must accept global processing."""

    global_processing: Literal[True]


class IndexAuthorization(Record):
    """One exact grant per service: the text model, the image model and Search."""

    text_embedding: Authorization
    image_embedding: GlobalAuthorization
    search: Authorization


class Clients(NamedTuple):
    openai: Any
    http: Any
    index: Any
    search: Any


ClientFactory = Callable[[IndexSettings], AbstractContextManager[Clients]]


@contextmanager
def open_clients(
    service: IndexSettings,
    credential: Any = None,
    http_transport: httpx.BaseTransport | None = None,
    search_transport: Any = None,
) -> Iterator[Clients]:
    """Entra-only clients with no automatic resubmission; closed when the run ends.

    The credential and transports are injectable only so tests can run the real clients
    against fake services; a run always signs in with the Azure CLI.
    """
    credential = credential or AzureCliCredential(tenant_id=service.tenant_id)
    token = get_bearer_token_provider(credential, COGNITIVE_SERVICES_SCOPE)
    timeout = service.request_timeout_seconds
    openai_client = OpenAI(
        base_url=service.openai_endpoint.rstrip("/") + "/openai/v1/",
        api_key=token,
        max_retries=0,
        timeout=timeout,
        http_client=httpx.Client(transport=http_transport, timeout=timeout)
        if http_transport
        else None,
    )

    def bearer(request: httpx.Request) -> httpx.Request:
        request.headers["Authorization"] = "Bearer " + token()
        return request

    http = httpx.Client(auth=bearer, timeout=timeout, transport=http_transport)
    options: dict[str, Any] = {"retry_total": 0}
    if search_transport is not None:
        options["transport"] = search_transport
    index_client = SearchIndexClient(service.search_endpoint, credential, **options)
    search_client = SearchClient(
        service.search_endpoint, service.index_name, credential, **options
    )
    try:
        yield Clients(openai_client, http, index_client, search_client)
    finally:
        search_client.close()
        index_client.close()
        http.close()
        openai_client.close()
        credential.close()


def index_definition(service: IndexSettings) -> dict[str, Any]:
    """REST shape. The text vector carries the native vectorizer, so a text query needs no code.

    The vectorizer calls the text deployment with the Search service's own identity; the image
    vector has none (Cohere is not a native vectorizer), so callers embed image queries.
    """

    def field(name: str, kind: str = "Edm.String", **flags: Any) -> dict[str, Any]:
        return {"name": name, "type": kind, "retrievable": True} | flags

    vector = "Collection(Edm.Single)"
    return {
        "name": service.index_name,
        "fields": [
            field("key", key=True, filterable=True),
            field("source_sha256", filterable=True),
            field("page", "Edm.Int32", filterable=True, sortable=True),
            field("origin", filterable=True, facetable=True),
            field("annotation_id", filterable=True),
            field("kind", filterable=True, facetable=True),
            field("text", searchable=True),
            field("box", "Collection(Edm.Double)"),
            field("reviewed_at"),
            field("document_sha256"),
            field(
                "text_vector",
                vector,
                searchable=True,
                retrievable=False,
                dimensions=service.text_dimensions,
                vectorSearchProfile=TEXT_PROFILE,
            ),
            field(
                "image_vector",
                vector,
                searchable=True,
                retrievable=False,
                dimensions=service.image_dimensions,
                vectorSearchProfile=IMAGE_PROFILE,
            ),
        ],
        "vectorSearch": {
            "algorithms": [
                {"name": "hnsw", "kind": "hnsw", "hnswParameters": {"metric": "cosine"}}
            ],
            "profiles": [
                {"name": TEXT_PROFILE, "algorithm": "hnsw", "vectorizer": TEXT_VECTORIZER},
                {"name": IMAGE_PROFILE, "algorithm": "hnsw"},
            ],
            "vectorizers": [
                {
                    "name": TEXT_VECTORIZER,
                    "kind": "azureOpenAI",
                    "azureOpenAIParameters": {
                        "resourceUri": service.openai_endpoint.rstrip("/"),
                        "deploymentId": service.text_deployment,
                        "modelName": service.text_model,
                    },
                }
            ],
        },
    }


def document_sha256(record: CorpusRecord, service: IndexSettings) -> str:
    """What the uploaded document depends on: the record and the models that embed it."""
    return digest(
        [
            INDEX_VERSION,
            record.content_sha256,
            service.text_model,
            service.text_model_version,
            service.text_dimensions,
            service.image_model,
            service.image_model_version,
            service.image_dimensions,
        ]
    )


def chunks[T](
    items: list[T], max_items: int, size: Callable[[T], int], max_size: int
) -> list[list[T]]:
    """Groups of at most `max_items` whose sizes add up to at most `max_size`, in order."""
    groups: list[list[T]] = []
    current: list[T] = []
    total = 0
    for item in items:
        weight = size(item)
        if weight > max_size:
            raise ValueError("one item exceeds a whole request's size limit")
        if current and (len(current) == max_items or total + weight > max_size):
            groups.append(current)
            current, total = [], 0
        current.append(item)
        total += weight
    if current:
        groups.append(current)
    return groups


def image_url(crop: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(crop).decode()


class IndexingError(ValueError):
    """A failure this module describes itself: its message holds no service or document text."""


class RateLimitedError(Exception):
    """A 429: not processed, so resending is safe. `wait` is the service's advice, capped."""

    def __init__(self, wait: float) -> None:
        super().__init__("rate limited")
        self.wait = wait


def rate_limited[T](
    action: Callable[[int], T],
    service: IndexSettings,
    sleep: Callable[[float], None],
    what: str,
) -> T:
    """Bounded retries on a 429 only; any other failure stops the run."""
    for attempt in range(service.rate_limit_retries + 1):
        try:
            return action(attempt)
        except RateLimitedError as limited:
            if attempt == service.rate_limit_retries:
                raise IndexingError(f"{what} still rate limited after its retries") from None
            LOGGER.warning(
                "%s rate limited; waiting %.1f s (retry %d of %d)",
                what,
                limited.wait,
                attempt + 1,
                service.rate_limit_retries,
            )
            sleep(limited.wait)
    raise ValueError("rate_limit_retries must not be negative")


def header_wait(headers: Any, attempt: int, cap: float) -> float:
    for name, scale in (("retry-after-ms", 1000), ("retry-after", 1)):
        try:
            return min(cap, max(0.0, float(headers[name]) / scale))
        except (KeyError, TypeError, ValueError):
            continue
    return min(cap, 2.0 ** (attempt + 1))


def embed_texts(
    client: Any, texts: list[str], service: IndexSettings, sleep: Callable[[float], None]
) -> list[list[float]]:
    """One grouped request for the whole batch; the answer must match it item for item."""

    def call(attempt: int) -> Any:
        try:
            return client.embeddings.create(
                model=service.text_deployment, input=texts, dimensions=service.text_dimensions
            )
        except RateLimitError as error:
            raise RateLimitedError(
                retry_after_seconds(error, attempt, service.rate_limit_max_wait_seconds)
            ) from None

    response = rate_limited(call, service, sleep, "Text embedding")
    data = sorted(response.data, key=lambda item: item.index)
    vectors = [list(item.embedding) for item in data]
    if [item.index for item in data] != list(range(len(texts))) or any(
        len(v) != service.text_dimensions for v in vectors
    ):
        raise IndexingError("text embedding answer does not match the request")
    return vectors


def embed_images(
    http: Any, crops: list[bytes], service: IndexSettings, sleep: Callable[[float], None]
) -> list[list[float]]:
    """Cohere's v2 embed API on the Foundry models endpoint, one grouped request per batch."""
    body = {
        "model": service.image_deployment,
        "input_type": "search_document",
        "embedding_types": ["float"],
        "output_dimension": service.image_dimensions,
        "inputs": [
            {"content": [{"type": "image_url", "image_url": {"url": image_url(c)}}]} for c in crops
        ],
    }
    url = service.models_endpoint.rstrip("/") + service.image_route

    def call(attempt: int) -> Any:
        response = http.post(url, json=body)
        if response.status_code == 429:
            raise RateLimitedError(
                header_wait(response.headers, attempt, service.rate_limit_max_wait_seconds)
            )
        if response.status_code != 200:
            # The body may echo the request or the endpoint: only the status is reported.
            raise IndexingError(f"image embedding failed with HTTP {response.status_code}")
        return response.json()

    answer = rate_limited(call, service, sleep, "Image embedding")
    vectors = (answer.get("embeddings") or {}).get("float")
    if (
        not isinstance(vectors, list)
        or len(vectors) != len(crops)
        or any(len(v) != service.image_dimensions for v in vectors)
    ):
        raise IndexingError("image embedding answer does not match the request")
    return vectors


def search_call[T](
    action: Callable[[], T], service: IndexSettings, sleep: Callable[[float], None], what: str
) -> T:
    def call(attempt: int) -> T:
        try:
            return action()
        except HttpResponseError as error:
            if error.status_code != 429:
                raise
            headers = getattr(error.response, "headers", {}) or {}
            raise RateLimitedError(
                header_wait(headers, attempt, service.rate_limit_max_wait_seconds)
            ) from None

    return rate_limited(call, service, sleep, what)


def check_results(results: list[Any], expected: int, what: str) -> None:
    """Every document of a batch must succeed; a partial batch stops the run (rerun is safe)."""
    failed = [r for r in results if not r.succeeded]
    if len(results) != expected or failed:
        codes = sorted({str(r.status_code) for r in failed})
        raise IndexingError(
            f"{what}: {len(failed)} document(s) failed (status {', '.join(codes)})"
        )


def search_document(record: CorpusRecord, doc_sha: str, vectors: dict) -> dict[str, Any]:
    document = {
        "key": record.key,
        "source_sha256": record.source_sha256,
        "page": record.page,
        "origin": record.origin,
        "annotation_id": record.annotation_id,
        "kind": record.kind,
        "text": record.text,
        "box": [record.box.x0, record.box.y0, record.box.x1, record.box.y1],
        "reviewed_at": record.reviewed_at,
        "document_sha256": doc_sha,
        "text_vector": vectors["text"],
    }
    if vectors.get("image") is not None:
        document["image_vector"] = vectors["image"]
    return document


def authorize(
    grants: IndexAuthorization,
    service: IndexSettings,
    source_sha256: str,
    pages: list[int],
    image_pages: set[int],
) -> None:
    """Check every grant before any client exists or any call is billed."""
    for number in pages:
        grants.search.check(service.search_endpoint, source_sha256, number)
        grants.text_embedding.check(service.openai_endpoint, source_sha256, number)
        if number in image_pages:
            grants.image_embedding.check(service.models_endpoint, source_sha256, number)


def index_document(
    source: Path,
    analysis: Analysis,
    review: Review,
    output: Path,
    settings: Settings,
    service: IndexSettings,
    grants: IndexAuthorization,
    client_factory: ClientFactory = open_clients,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Records offline, grants checked, then index, embed (saved before upload), push, prune."""
    protect_output(source, output)
    entries = build_corpus(source, analysis, review, settings, service.corpus)
    source_sha256 = analysis.source_sha256
    pages = sorted(p.geometry.page for p in analysis.pages)
    authorize(
        grants, service, source_sha256, pages, {r.page for r, crop in entries if crop is not None}
    )
    work = output / "index"
    vectors_dir = work / "vectors"
    wanted = {
        record.key: (record, crop, document_sha256(record, service)) for record, crop in entries
    }
    with client_factory(service) as clients:
        search_call(
            lambda: clients.index.create_or_update_index(index_definition(service)),
            service,
            sleep,
            "Index definition",
        )
        # One paged query lists what the index holds for this document (hex: no quoting).
        existing = {
            hit["key"]: (hit.get("page"), hit.get("document_sha256"))
            for hit in search_call(
                lambda: list(
                    clients.search.search(
                        search_text="*",
                        filter=f"source_sha256 eq '{source_sha256}'",
                        select=["key", "page", "document_sha256"],
                    )
                ),
                service,
                sleep,
                "Index listing",
            )
        }
        todo = [key for key, (_, _, sha) in wanted.items() if existing.get(key, (0, ""))[1] != sha]
        vectors: dict[str, dict] = {}
        for key in todo:
            path = vectors_dir / f"{key}.json"
            if path.exists():
                saved = read_json(path, settings.max_json_bytes)
                if saved.get("document_sha256") == wanted[key][2]:
                    vectors[key] = saved
        reused = len(vectors)
        # Each group's vectors are saved as soon as it answers: no paid answer is asked twice.
        missing_text = [k for k in todo if k not in vectors]
        for group in chunks(
            missing_text,
            service.text_max_inputs,
            lambda k: len(wanted[k][0].text.encode("utf-8")),
            service.text_max_request_tokens,
        ):
            for key, vector in zip(
                group,
                embed_texts(clients.openai, [wanted[k][0].text for k in group], service, sleep),
                strict=True,
            ):
                vectors[key] = {"document_sha256": wanted[key][2], "text": vector, "image": None}
                write_json(vectors_dir / f"{key}.json", vectors[key])
        missing_image = [
            k for k in todo if wanted[k][1] is not None and vectors[k].get("image") is None
        ]
        for group in chunks(
            missing_image,
            service.image_max_inputs,
            lambda k: len(image_url(wanted[k][1])),
            service.image_max_request_bytes,
        ):
            for key, vector in zip(
                group,
                embed_images(clients.http, [wanted[k][1] for k in group], service, sleep),
                strict=True,
            ):
                vectors[key]["image"] = vector
                write_json(vectors_dir / f"{key}.json", vectors[key])
        documents = [search_document(wanted[k][0], wanted[k][2], vectors[k]) for k in todo]
        for batch in chunks(
            documents,
            service.search_max_documents,
            lambda d: len(json.dumps(d)) + 2,
            service.search_max_request_bytes,
        ):
            results = search_call(
                lambda b=batch: clients.search.merge_or_upload_documents(documents=b),
                service,
                sleep,
                "Index upload",
            )
            check_results(results, len(batch), "Index upload")
        # Only once every upload succeeded, and only on the pages this analysis covers (another
        # analysis of the same PDF may hold other pages): records no longer produced leave.
        stale = sorted(
            key for key, (page, _) in existing.items() if key not in wanted and page in set(pages)
        )
        for batch in chunks(
            [{"key": k} for k in stale],
            service.search_max_documents,
            lambda d: len(json.dumps(d)) + 2,
            service.search_max_request_bytes,
        ):
            results = search_call(
                lambda b=batch: clients.search.delete_documents(documents=b),
                service,
                sleep,
                "Index delete",
            )
            check_results(results, len(batch), "Index delete")
    origins = [r.origin for r, _ in entries]
    manifest = {
        "schema_version": "1",
        "source_sha256": source_sha256,
        "analysis_sha256": digest(analysis),
        "index_name": service.index_name,
        "index_version": INDEX_VERSION,
        "records": {o: origins.count(o) for o in sorted(set(origins))},
        "uploaded": len(todo),
        "unchanged": len(wanted) - len(todo),
        "reused_vectors": reused,
        "text_embeddings": len(missing_text),
        "image_embeddings": len(missing_image),
        "deleted": len(stale),
        "models": {
            "text": [service.text_model, service.text_model_version, service.text_dimensions],
            "image": [service.image_model, service.image_model_version, service.image_dimensions],
        },
        "grants": {
            "text_embedding": grants.text_embedding.target_reference,
            "image_embedding": grants.image_embedding.target_reference,
            "search": grants.search.target_reference,
        },
        "warnings": [
            "Printed text is Document Intelligence output, not reviewed by a person",
            "Only explicitly approved handwriting readings are indexed",
        ],
    }
    write_json(work / "manifest.json", manifest)
    return manifest


def main(
    argv: list[str] | None = None,
    client_factory: ClientFactory = open_clients,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--analysis", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--authorization", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for name in SDK_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        service = load_index_settings()
    except ValidationError:
        # Pydantic messages echo the input value, which may be an endpoint or tenant.
        LOGGER.error("Knowledge index settings are invalid; check the environment values")
        return 1
    except ValueError as error:
        # The message lists only the missing variable names, never their values.
        LOGGER.error("%s", error)
        return 1
    try:
        settings = load_settings(args.config)
        analysis = Analysis.model_validate(read_json(args.analysis, settings.max_json_bytes))
        review = Review.model_validate(read_json(args.review, settings.max_json_bytes))
        grants = IndexAuthorization.model_validate(
            read_json(args.authorization, settings.max_json_bytes)
        )
        manifest = index_document(
            args.source,
            analysis,
            review,
            args.output,
            settings,
            service,
            grants,
            client_factory,
            sleep,
        )
        LOGGER.info(
            "Indexed %d record(s): %d uploaded, %d unchanged, %d deleted",
            manifest["uploaded"] + manifest["unchanged"],
            manifest["uploaded"],
            manifest["unchanged"],
            manifest["deleted"],
        )
        return 0
    except IndexingError as error:
        LOGGER.error("Indexing failed: %s", error)
        return 1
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
        httpx.HTTPError,
    ) as error:
        # Never log service messages, endpoints, document text, file names or identifiers.
        status = getattr(error, "status_code", None)
        LOGGER.error(
            "Indexing failed (%s%s); inspect inputs, approval, sign-in and network access",
            type(error).__name__,
            f", HTTP {status}" if status else "",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
