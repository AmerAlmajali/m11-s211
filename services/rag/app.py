"""rag service — answers questions over a small grounded corpus.

Exposes:
- POST /rag/answer — RAG answer endpoint
- GET  /metrics    — Prometheus text format
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel
from starlette.responses import Response

SERVICE = os.environ.get("SERVICE_NAME", "rag")
app = FastAPI()

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(SERVICE)


REQUESTS = Counter(
    "service_requests_total", "Requests per endpoint", ["service", "endpoint", "status"]
)
LATENCY = Histogram(
    "service_request_latency_seconds",
    "Request latency by endpoint",
    ["service", "endpoint"],
)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    LATENCY.labels(SERVICE, request.url.path).observe(elapsed_ms / 1000.0)
    REQUESTS.labels(SERVICE, request.url.path, str(response.status_code)).inc()
    response.headers["x-request-id"] = request_id
    logger.info(
        json.dumps(
            {
                "service": SERVICE,
                "request_id": request_id,
                "path": request.url.path,
                "status": response.status_code,
                "latency_ms": round(elapsed_ms, 3),
            }
        )
    )
    return response


class AnswerIn(BaseModel):
    question: str


# --- domain data -----------------------------------------------------------
# Small grounded corpus, one short paragraph per company. Kept intentionally
# tiny and self-contained so the service has no external data dependency.
CORPUS = [
    {
        "id": "openai-1",
        "company": "OpenAI",
        "text": (
            "OpenAI is an AI research and deployment company best known for "
            "the GPT model family and the ChatGPT product, which it develops "
            "and makes available through both consumer apps and an API."
        ),
    },
    {
        "id": "anthropic-1",
        "company": "Anthropic",
        "text": (
            "Anthropic is an AI safety focused company that builds the Claude "
            "family of models, with a stated mission of researching and "
            "deploying AI systems that are safe, steerable, and reliable."
        ),
    },
    {
        "id": "google-1",
        "company": "Google",
        "text": (
            "Google is a technology company whose core business is search and "
            "advertising, and which also develops cloud infrastructure, "
            "Android, and a family of AI models under the Gemini brand."
        ),
    },
    {
        "id": "microsoft-1",
        "company": "Microsoft",
        "text": (
            "Microsoft is a technology company known for the Windows "
            "operating system and Office productivity suite, and it operates "
            "the Azure cloud platform used for enterprise and AI workloads."
        ),
    },
    {
        "id": "meta-1",
        "company": "Meta",
        "text": (
            "Meta builds social platforms including Facebook and Instagram, "
            "and develops the open-weight Llama family of large language "
            "models alongside virtual and augmented reality hardware."
        ),
    },
    {
        "id": "apple-1",
        "company": "Apple",
        "text": (
            "Apple designs consumer hardware such as the iPhone and Mac, and "
            "is known for tightly integrating its devices with its own "
            "operating systems and services ecosystem."
        ),
    },
]

DECLINE = "I don't have enough grounded context to answer that."
_MIN_OVERLAP = 1


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _retrieve(question: str) -> tuple[dict | None, int]:
    q_lower = question.lower()

    # An explicit company name mention is a much stronger signal than
    # generic word overlap (e.g. "research", "business") which can otherwise
    # point at the wrong company's paragraph.
    named_matches = [doc for doc in CORPUS if doc["company"].lower() in q_lower]
    if named_matches:
        doc = named_matches[0]
        score = len(_words(question) & _words(doc["text"] + " " + doc["company"]))
        return doc, max(score, _MIN_OVERLAP)

    q_words = _words(question)
    best_doc = None
    best_score = 0
    for doc in CORPUS:
        doc_words = _words(doc["text"] + " " + doc["company"])
        score = len(q_words & doc_words)
        if score > best_score:
            best_score = score
            best_doc = doc
    return best_doc, best_score


@app.post("/rag/answer")
def answer(payload: AnswerIn) -> dict:
    doc, score = _retrieve(payload.question)
    if doc is None or score < _MIN_OVERLAP:
        return {"answer": DECLINE, "sources": []}
    return {"answer": doc["text"], "sources": [doc["id"]]}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
