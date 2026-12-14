"""Knowledge records and the index stage, offline: fake embedding and Search clients."""

import io
import json
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import requests
from azure.core.credentials import AccessToken, AccessTokenInfo
from azure.core.exceptions import HttpResponseError
from azure.core.pipeline.transport import RequestsTransport
from openai import RateLimitError

from handwritten_docs import index as stage
from handwritten_docs.config import (
    INDEX_ENVIRONMENT,
    CorpusSettings,
    IndexSettings,
    Settings,
    load_index_settings,
)
from handwritten_docs.corpus import APPROVED, PRINTED, build_corpus, printed_words
from handwritten_docs.demo import generate
from handwritten_docs.models import Review
from handwritten_docs.pipeline import analyze, create_review
from handwritten_docs.storage import file_hash, write_json

TEXT_DIMS, IMAGE_DIMS = 8, 256
SERVICE = IndexSettings(
    tenant_id="tenant",
    search_endpoint="https://search.example",
    openai_endpoint="https://openai.example",
    text_deployment="knowledge-text-embedding",
    text_model="text-embedding-3-large",
    text_model_version="1",
    text_dimensions=TEXT_DIMS,
    models_endpoint="https://models.example",
    image_deployment="knowledge-embedding",
    image_model="Cohere-Embed-V5-Pro",
    image_model_version="1",
    image_dimensions=IMAGE_DIMS,
)


def approve(review: Review, index: int, text: str | None = None) -> None:
    decision = review.decisions[index]
    decision.state = "approved"
    decision.reviewer = "Synthetic reviewer"
    decision.reviewed_at = "2026-12-13T00:00:00Z"
    if text is not None:
        decision.text = text


@pytest.fixture
def case(tmp_path: Path) -> tuple:
    source, evidence = generate(tmp_path / "input")
    settings = Settings()
    output = tmp_path / "run"
    analysis = analyze(source, evidence, output, "1", settings)
    review = create_review(source, analysis, output, settings)
    return source, output, settings, analysis, review


def grant(source: Path, endpoint: str, **extra: object) -> dict:
    return {
        "source_sha256": file_hash(source),
        "endpoint": endpoint,
        "approved_pages": [1],
        "target_reference": "synthetic target",
        "data_permission_reference": "synthetic data",
    } | extra


def grants(source: Path) -> stage.IndexAuthorization:
    return stage.IndexAuthorization.model_validate(
        {
            "text_embedding": grant(source, SERVICE.openai_endpoint),
            "image_embedding": grant(source, SERVICE.models_endpoint, global_processing=True),
            "search": grant(source, SERVICE.search_endpoint),
        }
    )


class FakeOpenAI:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.failures: list[Exception] = []
        self.embeddings = self

    def create(self, model: str, dimensions: int, **request: list[str]) -> SimpleNamespace:
        texts = request["input"]
        assert model == SERVICE.text_deployment and dimensions == TEXT_DIMS
        if self.failures:
            raise self.failures.pop(0)
        self.calls.append(list(texts))
        return SimpleNamespace(
            data=[
                SimpleNamespace(index=i, embedding=[float(len(t))] * TEXT_DIMS)
                for i, t in reversed(list(enumerate(texts)))
            ]
        )


class FakeHttp:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.responses: list[httpx.Response] = []

    def post(self, url: str, json: dict) -> httpx.Response:
        assert url == "https://models.example/providers/cohere/v2/embed"
        assert json["input_type"] == "search_document"
        assert json["output_dimension"] == IMAGE_DIMS
        self.calls.append(json)
        if self.responses:
            return self.responses.pop(0)
        vectors = [[0.5] * IMAGE_DIMS for _ in json["inputs"]]
        return httpx.Response(200, json={"embeddings": {"float": vectors}})


class FakeIndex:
    def __init__(self) -> None:
        self.definitions: list[dict] = []

    def create_or_update_index(self, definition: dict) -> None:
        self.definitions.append(definition)


class FakeSearch:
    def __init__(self) -> None:
        self.store: dict[str, dict] = {}
        self.uploads: list[list[dict]] = []
        self.deletes: list[list[dict]] = []
        self.failures: list[Exception] = []
        self.fail_keys: set[str] = set()

    def search(self, search_text: str, select: list[str], **query: str) -> list[dict]:
        assert search_text == "*" and select == ["key", "page", "document_sha256"]
        source = query["filter"].split("'")[1]
        return [
            {k: d.get(k) for k in select}
            for d in self.store.values()
            if d["source_sha256"] == source
        ]

    def _results(self, documents: list[dict]) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                key=d["key"],
                succeeded=d["key"] not in self.fail_keys,
                status_code=503 if d["key"] in self.fail_keys else 200,
            )
            for d in documents
        ]

    def merge_or_upload_documents(self, documents: list[dict]) -> list[SimpleNamespace]:
        if self.failures:
            raise self.failures.pop(0)
        self.uploads.append(documents)
        for d in documents:
            if d["key"] not in self.fail_keys:
                self.store[d["key"]] = d
        return self._results(documents)

    def delete_documents(self, documents: list[dict]) -> list[SimpleNamespace]:
        self.deletes.append(documents)
        for d in documents:
            self.store.pop(d["key"], None)
        return self._results(documents)


class Fakes:
    def __init__(self) -> None:
        self.openai, self.http = FakeOpenAI(), FakeHttp()
        self.index, self.search = FakeIndex(), FakeSearch()
        self.opened = 0
        self.sleeps: list[float] = []

    def factory(self, service: IndexSettings):
        @contextmanager
        def clients():
            self.opened += 1
            yield stage.Clients(self.openai, self.http, self.index, self.search)

        return clients()


def run(case: tuple, fakes: Fakes, service: IndexSettings = SERVICE, **kwargs) -> dict:
    source, output, settings, analysis, review = case
    return stage.index_document(
        source,
        analysis,
        review,
        output,
        settings,
        service,
        kwargs.get("grants") or grants(source),
        fakes.factory,
        fakes.sleeps.append,
    )


def records(case: tuple) -> list:
    source, _, settings, analysis, review = case
    return build_corpus(source, analysis, review, settings, CorpusSettings())


# Corpus gate


def test_only_approved_readings_become_handwriting_records(case: tuple) -> None:
    *_, review = case
    assert [r.origin for r, _ in records(case)] == [PRINTED]
    approve(review, 0)
    review.decisions[1].state = "rejected"
    entries = records(case)
    handwriting = [(r, crop) for r, crop in entries if r.origin == APPROVED]
    assert [r.text for r, _ in handwriting] == ["Check clearance"]
    record, crop = handwriting[0]
    assert crop.startswith(b"\x89PNG") and record.crop_sha256
    assert record.annotation_id == case[3].pages[0].annotations[0].id


def test_printed_text_never_carries_handwriting(case: tuple) -> None:
    *_, analysis, review = case
    page = analysis.pages[0]
    covered = {i for a in page.annotations for i in a.word_indexes}
    printed = printed_words(page)
    assert printed and all(not w.handwritten for w in printed)
    assert not {page.words.index(w) for w in printed} & covered
    text = " ".join(r.text for r, _ in records(case) if r.origin == PRINTED)
    assert "Printed heading" in text
    for annotation in page.annotations:
        assert annotation.ocr_text not in text or not annotation.ocr_text
    assert "STALE_CLEARANCE" not in text


def test_reviewer_text_is_indexed_and_blank_approvals_skipped(case: tuple) -> None:
    source, output, settings, analysis, review = case
    approve(review, 0, "Check clearance twice")
    refreshed = create_review(source, analysis, output, settings, review)
    approve(refreshed, 0)
    approve(refreshed, 1, "")
    refreshed = create_review(source, analysis, output, settings, refreshed)
    approve(refreshed, 0)
    approve(refreshed, 1)
    texts = [
        r.text for r, _ in build_corpus(source, analysis, refreshed, settings, CorpusSettings())
    ]
    assert "Check clearance twice" in texts
    assert "" not in texts and len([t for t in texts if t]) == len(texts)


def test_stale_or_foreign_review_is_refused(case: tuple) -> None:
    source, _, settings, analysis, review = case
    approve(review, 0, "edited after review without a refresh")
    with pytest.raises(ValueError, match="stale approval binding"):
        records(case)
    foreign = review.model_copy(update={"analysis_sha256": "0" * 64})
    with pytest.raises(ValueError, match="another analysis"):
        build_corpus(source, analysis, foreign, settings, CorpusSettings())
    partial = review.model_copy(update={"decisions": review.decisions[1:]})
    with pytest.raises(ValueError, match="exactly match"):
        build_corpus(source, analysis, partial, settings, CorpusSettings())


def test_changed_source_is_refused(case: tuple) -> None:
    source, *_ = case
    source.write_bytes(source.read_bytes() + b"\n%changed")
    with pytest.raises(ValueError, match="source changed"):
        records(case)


def test_too_long_approved_reading_stops_instead_of_truncating(case: tuple) -> None:
    source, output, settings, analysis, review = case
    approve(review, 0, "x" * 150)
    refreshed = create_review(source, analysis, output, settings, review)
    approve(refreshed, 0)
    with pytest.raises(ValueError, match="embedding input limit"):
        build_corpus(source, analysis, refreshed, settings, CorpusSettings(max_text_bytes=100))


def test_long_printed_text_is_cut_into_records(case: tuple) -> None:
    source, _, settings, analysis, review = case
    words = sum(len(w.text) for w in printed_words(analysis.pages[0]))
    small = CorpusSettings(max_text_bytes=max(100, words // 2))
    entries = build_corpus(source, analysis, review, settings, small)
    assert all(len(r.text.encode()) <= small.max_text_bytes for r, _ in entries)
    keys = [r.key for r, _ in entries]
    assert len(set(keys)) == len(keys)


# Batching


def test_chunks_respect_count_and_size_limits() -> None:
    assert stage.chunks([1, 1, 1, 1, 1], 2, lambda x: x, 100) == [[1, 1], [1, 1], [1]]
    assert stage.chunks([3, 3, 3], 10, lambda x: x, 7) == [[3, 3], [3]]
    with pytest.raises(ValueError, match="size limit"):
        stage.chunks([8], 10, lambda x: x, 7)


def test_requests_are_grouped_to_each_limit(case: tuple) -> None:
    *_, review = case
    approve(review, 0)
    fakes = Fakes()
    run(case, fakes)
    assert len(fakes.openai.calls) == 1 and len(fakes.openai.calls[0]) == 2
    assert len(fakes.http.calls) == 1 and len(fakes.http.calls[0]["inputs"]) == 1
    assert len(fakes.search.uploads) == 1 and len(fakes.search.uploads[0]) == 2
    shutil.rmtree(case[1] / "index")
    fakes = Fakes()
    tight = SERVICE.model_copy(update={"text_max_inputs": 1, "search_max_documents": 1})
    run(case, fakes, tight)
    assert [len(c) for c in fakes.openai.calls] == [1, 1]
    assert [len(u) for u in fakes.search.uploads] == [1, 1]


# Index stage


def test_index_definition_has_native_text_vectorizer(case: tuple) -> None:
    fakes = Fakes()
    run(case, fakes)
    definition = fakes.index.definitions[0]
    fields = {f["name"]: f for f in definition["fields"]}
    assert fields["key"]["key"] is True
    assert fields["text_vector"]["dimensions"] == TEXT_DIMS
    assert fields["image_vector"]["dimensions"] == IMAGE_DIMS
    profiles = {p["name"]: p for p in definition["vectorSearch"]["profiles"]}
    assert (
        profiles[fields["text_vector"]["vectorSearchProfile"]]["vectorizer"] == "text-vectorizer"
    )
    assert "vectorizer" not in profiles[fields["image_vector"]["vectorSearchProfile"]]
    vectorizer = definition["vectorSearch"]["vectorizers"][0]
    assert vectorizer["kind"] == "azureOpenAI"
    assert vectorizer["azureOpenAIParameters"] == {
        "resourceUri": "https://openai.example",
        "deploymentId": "knowledge-text-embedding",
        "modelName": "text-embedding-3-large",
    }
    assert "apiKey" not in vectorizer["azureOpenAIParameters"]


def test_rerun_is_idempotent_and_resyncs_the_document(case: tuple) -> None:
    *_, output, _, _, review = case
    approve(review, 0)
    fakes = Fakes()
    first = run(case, fakes)
    assert first["uploaded"] == 2 and first["deleted"] == 0
    keys = set(fakes.search.store)
    approved = [d for d in fakes.search.store.values() if d["origin"] == APPROVED][0]
    assert approved["image_vector"] == [0.5] * IMAGE_DIMS
    assert (
        "image_vector" not in [d for d in fakes.search.store.values() if d["origin"] == PRINTED][0]
    )
    second = run(case, fakes)
    assert second["uploaded"] == 0 and second["unchanged"] == 2
    assert len(fakes.openai.calls) == 1 and len(fakes.http.calls) == 1
    assert set(fakes.search.store) == keys
    review.decisions[0].state = "pending"
    third = run(case, fakes)
    assert third["deleted"] == 1
    assert [d["origin"] for d in fakes.search.store.values()] == [PRINTED]
    assert (output / "index" / "manifest.json").exists()


def test_grants_are_checked_before_any_client_opens(case: tuple) -> None:
    source, *_, review = case
    approve(review, 0)
    fakes = Fakes()
    wrong = grants(source).model_copy(
        update={
            "image_embedding": stage.GlobalAuthorization.model_validate(
                grant(source, "https://other.example", global_processing=True)
            )
        }
    )
    with pytest.raises(PermissionError):
        run(case, fakes, grants=wrong)
    assert fakes.opened == 0
    with pytest.raises(ValueError):
        stage.GlobalAuthorization.model_validate(grant(source, SERVICE.models_endpoint))


def rate_limit() -> RateLimitError:
    response = httpx.Response(
        429, headers={"retry-after-ms": "1500"}, request=httpx.Request("POST", "https://x")
    )
    return RateLimitError("slow down", response=response, body=None)


def test_rate_limits_are_retried_a_bounded_number_of_times(case: tuple) -> None:
    *_, review = case
    approve(review, 0)
    fakes = Fakes()
    fakes.openai.failures = [rate_limit()]
    fakes.http.responses = [httpx.Response(429, headers={"retry-after": "2"})]
    run(case, fakes)
    assert fakes.sleeps == [1.5, 2.0]
    shutil.rmtree(case[1] / "index")
    fakes = Fakes()
    fakes.openai.failures = [rate_limit()] * (SERVICE.rate_limit_retries + 1)
    with pytest.raises(ValueError, match="still rate limited"):
        run(case, fakes)
    assert fakes.search.uploads == []


def test_other_failures_stop_the_run(case: tuple) -> None:
    *_, review = case
    approve(review, 0)
    fakes = Fakes()
    fakes.http.responses = [httpx.Response(400, json={"message": "endpoint text"})]
    with pytest.raises(ValueError, match="HTTP 400"):
        run(case, fakes)
    assert fakes.search.uploads == [] and fakes.sleeps == []
    fakes = Fakes()
    forbidden = HttpResponseError(message="forbidden")
    forbidden.status_code = 403
    fakes.search.failures = [forbidden]
    with pytest.raises(HttpResponseError):
        run(case, fakes)


def test_answer_that_does_not_match_the_request_stops(case: tuple) -> None:
    *_, review = case
    approve(review, 0)
    fakes = Fakes()
    fakes.http.responses = [httpx.Response(200, json={"embeddings": {"float": [[0.1] * 3]}})]
    with pytest.raises(ValueError, match="does not match"):
        run(case, fakes)


def test_partial_batch_stops_before_deletes_and_rerun_reuses_vectors(case: tuple) -> None:
    *_, review = case
    approve(review, 0)
    fakes = Fakes()
    run(case, fakes)
    fakes.search.store["0" * 64] = {
        "key": "0" * 64,
        "page": 1,
        "source_sha256": case[3].source_sha256,
    }
    # Another analysis of the same PDF indexed page 2: this one never deletes it.
    fakes.search.store["1" * 64] = {
        "key": "1" * 64,
        "page": 2,
        "source_sha256": case[3].source_sha256,
    }
    review.decisions[0].reviewed_at = "2026-12-14T00:00:00Z"
    fakes.search.fail_keys = {next(k for k, d in fakes.search.store.items() if d.get("origin"))}
    with pytest.raises(ValueError, match="failed"):
        run(case, fakes)
    assert fakes.search.deletes == []
    calls = len(fakes.openai.calls), len(fakes.http.calls)
    fakes.search.fail_keys = set()
    result = run(case, fakes)
    assert (len(fakes.openai.calls), len(fakes.http.calls)) == calls
    assert result["reused_vectors"] == result["uploaded"] and result["deleted"] == 1
    assert "1" * 64 in fakes.search.store and "0" * 64 not in fakes.search.store


def test_index_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in INDEX_ENVIRONMENT.values():
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="AZURE_SEARCH_ENDPOINT"):
        load_index_settings()
    values = {
        "tenant_id": "t",
        "search_endpoint": "https://s",
        "openai_endpoint": "https://o",
        "text_deployment": "knowledge-text-embedding",
        "text_model": "text-embedding-3-large",
        "text_model_version": "1",
        "models_endpoint": "https://m",
        "image_deployment": "knowledge-embedding",
        "image_model": "Cohere-Embed-V5-Pro",
        "image_model_version": "1",
    }
    for key, name in INDEX_ENVIRONMENT.items():
        monkeypatch.setenv(name, values[key])
    monkeypatch.setenv("HANDWRITTEN_DOCS_SEARCH_INDEX", "my-index")
    service = load_index_settings()
    assert service.index_name == "my-index" and service.text_dimensions == 3072
    assert service.image_dimensions == 2048


def test_cli_logs_no_service_text(case: tuple, monkeypatch, caplog, tmp_path: Path) -> None:
    source, output, settings, analysis, review = case
    monkeypatch.setattr(stage, "load_index_settings", lambda: SERVICE)
    approve(review, 0)
    write_json(tmp_path / "review.json", review)
    write_json(tmp_path / "grants.json", grants(source))
    fakes = Fakes()
    fakes.http.responses = [httpx.Response(500, json={"message": "https://models.example"})]
    code = stage.main(
        [
            str(source),
            "--analysis",
            str(output / "analysis.json"),
            "--review",
            str(tmp_path / "review.json"),
            "--output",
            str(tmp_path / "indexed"),
            "--authorization",
            str(tmp_path / "grants.json"),
        ],
        fakes.factory,
        fakes.sleeps.append,
    )
    assert code == 1
    assert "models.example" not in caplog.text and "HTTP 500" in caplog.text


def test_failed_image_call_keeps_paid_text_vectors(case: tuple) -> None:
    *_, review = case
    approve(review, 0)
    fakes = Fakes()
    fakes.http.responses = [httpx.Response(500)]
    with pytest.raises(ValueError, match="HTTP 500"):
        run(case, fakes)
    assert len(fakes.openai.calls) == 1
    run(case, fakes)
    assert len(fakes.openai.calls) == 1 and len(fakes.http.calls) == 2


class Raw(io.BytesIO):
    """azure-core sets attributes on the raw stream, which a plain BytesIO refuses."""


class Recorder(requests.adapters.BaseAdapter):
    """A fake Search service behind the real azure-core requests transport."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[requests.PreparedRequest] = []

    def send(self, request: requests.PreparedRequest, **kwargs: object) -> requests.Response:
        self.requests.append(request)
        body = json.loads(request.body) if request.body else {}
        if request.method == "PUT":
            payload, status = body, 201
        elif request.path_url.split("?")[0].endswith("search.post.search"):
            payload, status = {"value": []}, 200
        else:
            payload = {
                "value": [
                    {"key": d["key"], "status": True, "errorMessage": None, "statusCode": 201}
                    for d in body["value"]
                ]
            }
            status = 200
        response = requests.Response()
        response.status_code = status
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(payload).encode()
        response.raw = Raw(response._content)
        response.request, response.url = request, request.url
        return response

    def close(self) -> None:
        pass


class Credential:
    def get_token(self, *scopes: str, **kwargs: object) -> AccessToken:
        return AccessToken("synthetic-token", int(time.time()) + 3600)

    def get_token_info(self, *scopes: str, **kwargs: object) -> AccessTokenInfo:
        return AccessTokenInfo("synthetic-token", int(time.time()) + 3600)

    def close(self) -> None:
        pass


def test_real_clients_send_the_expected_requests(case: tuple) -> None:
    *_, review = case
    approve(review, 0)
    seen: list[httpx.Request] = []

    def models(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        if request.url.path == "/openai/v1/embeddings":
            data = [
                {"object": "embedding", "index": i, "embedding": [0.1] * TEXT_DIMS}
                for i in range(len(body["input"]))
            ]
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": data,
                    "model": "m",
                    "usage": {"prompt_tokens": 1, "total_tokens": 1},
                },
            )
        assert request.url.path == "/providers/cohere/v2/embed"
        return httpx.Response(
            200, json={"embeddings": {"float": [[0.2] * IMAGE_DIMS for _ in body["inputs"]]}}
        )

    search = Recorder()
    session = requests.Session()
    session.mount("https://", search)

    def factory(service: IndexSettings):
        return stage.open_clients(
            service, Credential(), httpx.MockTransport(models), RequestsTransport(session=session)
        )

    source, output, settings, analysis, _ = case
    result = stage.index_document(
        source, analysis, review, output, settings, SERVICE, grants(source), factory, time.sleep
    )
    assert result["uploaded"] == 2
    assert {r.headers["Authorization"] for r in seen} == {"Bearer synthetic-token"}
    assert [r.url.path for r in seen] == ["/openai/v1/embeddings", "/providers/cohere/v2/embed"]
    put, listing, upload = search.requests
    definition = json.loads(put.body)
    assert definition["vectorSearch"]["vectorizers"][0]["kind"] == "azureOpenAI"
    assert "handwritten-docs" in put.path_url
    assert json.loads(listing.body)["filter"] == f"source_sha256 eq '{analysis.source_sha256}'"
    uploaded = json.loads(upload.body)["value"]
    assert {d["@search.action"] for d in uploaded} == {"mergeOrUpload"}
    assert all(r.headers["Authorization"] == "Bearer synthetic-token" for r in search.requests)
