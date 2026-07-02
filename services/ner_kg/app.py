"""ner-kg service — extracts entities and answers KG queries.

Exposes:
- POST /extract   — entity extraction from a text
- POST /kg/query  — small KG lookup
- GET  /metrics   — Prometheus text format

Honors Track — TODO implementations required. The starter wires the FastAPI
surface, instrumentation, and the request-id header echo; learners implement
the actual extraction + KG logic.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
import re

from fastapi import FastAPI, Request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel
from starlette.responses import Response

SERVICE = os.environ.get("SERVICE_NAME", "ner-kg")
app = FastAPI()

# Structured logger -- emits one JSON line per request that includes the
# X-Request-ID so cross-service logs can be joined by id (Task 4 in the
# learner guide). The handler ships configured at INFO; the middleware
# below writes one log line per response.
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


class ExtractIn(BaseModel):
    text: str


class KgQueryIn(BaseModel):
    cypher: str


KG_FACTS = {
    "openai": {
        "name": "OpenAI",
        "ceo": "Sam Altman",
        "founded": 2015,
        "hq": "San Francisco",
    },
    "anthropic": {
        "name": "Anthropic",
        "ceo": "Dario Amodei",
        "founded": 2021,
        "hq": "San Francisco",
    },
    "google": {
        "name": "Google",
        "ceo": "Sundar Pichai",
        "founded": 1998,
        "hq": "Mountain View",
    },
    "microsoft": {
        "name": "Microsoft",
        "ceo": "Satya Nadella",
        "founded": 1975,
        "hq": "Redmond",
    },
    "meta": {
        "name": "Meta",
        "ceo": "Mark Zuckerberg",
        "founded": 2004,
        "hq": "Menlo Park",
    },
    "apple": {"name": "Apple", "ceo": "Tim Cook", "founded": 1976, "hq": "Cupertino"},
}


def _normalize(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


@app.post("/extract")
def extract(payload: ExtractIn) -> dict:
    """TODO: implement entity extraction.

    Return a dict like {"entities": [{"text": ..., "label": ...}, ...]}.
    """
    lower = payload.text.lower()
    entities = []
    for key, fact in KG_FACTS.items():
        if key in lower or fact["name"].lower() in lower:
            entities.append({"text": fact["name"], "label": "ORG"})
        ceo = fact["ceo"]
        if ceo.lower() in lower:
            entities.append({"text": ceo, "label": "PERSON"})
    return {"entities": entities}


@app.post("/kg/query")
def kg_query(payload: KgQueryIn) -> dict:
    """TODO: implement KG lookup.

    Return a dict like {"rows": [...]}.
    """
    name_match = re.search(
        r"name:\s*['\"]([^'\"]+)['\"]", payload.cypher, re.IGNORECASE
    )
    if not name_match:
        return {"rows": []}

    key = _normalize(name_match.group(1))
    fact = KG_FACTS.get(key)
    if not fact:
        return {"rows": []}

    attr_match = re.search(r"RETURN\s+\w+\.(\w+)", payload.cypher, re.IGNORECASE)
    if attr_match:
        attr = attr_match.group(1).strip().lower()
        if attr not in fact:
            return {"rows": []}
        return {"rows": [{attr: fact[attr]}]}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
