"""router service — classifies a question and forwards to the right backend.

Exposes:
- POST /route      — classify + forward; returns the backend's response plus the routing decision
- GET  /metrics    — Prometheus text format
- GET  /decisions  — recent routing decisions (in-memory log, for analyze_routing.py)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from collections import deque
from typing import Literal, Optional

import httpx
from fastapi import FastAPI, Request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel
from starlette.responses import Response

SERVICE = os.environ.get("SERVICE_NAME", "router")
NER_KG_URL = os.environ.get("NER_KG_URL", "http://ner-kg:8000")
RAG_URL = os.environ.get("RAG_URL", "http://rag:8000")

app = FastAPI()

# Structured logger -- emits one JSON line per request that includes the
# X-Request-ID, matching the ner-kg and rag services, so `docker compose
# logs | grep <request-id>` shows a continuous trace across all three
# services rather than just the two downstream backends.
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
ROUTING_DECISIONS = Counter(
    "router_decisions_total", "Routing decisions by target backend", ["target"]
)

# In-memory routing decision log. Bounded to keep memory predictable in CI.
_DECISIONS: deque[dict] = deque(maxlen=1000)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    request.state.request_id = request_id
    start = time.perf_counter()
    response = await call_next(request)
    elapsed = time.perf_counter() - start
    LATENCY.labels(SERVICE, request.url.path).observe(elapsed)
    REQUESTS.labels(SERVICE, request.url.path, str(response.status_code)).inc()
    response.headers["x-request-id"] = request_id
    logger.info(
        json.dumps(
            {
                "service": SERVICE,
                "request_id": request_id,
                "path": request.url.path,
                "status": response.status_code,
                "latency_ms": round(elapsed * 1000.0, 3),
            }
        )
    )
    return response


class RouteIn(BaseModel):
    question: str


Target = Literal["ner-kg", "rag"]

# --- classifier --------------------------------------------------------
# Rule-based on purpose: questions asking for a specific structured fact
# (CEO / founding year / HQ) or explicitly asking to extract/list entities
# go to ner-kg. Open-ended "what/why/how/explain/tell me about" questions
# go to rag. See architecture.md for the rationale.
KG_FACT_KEYWORDS = [
    "ceo",
    "chief executive",
    "founded",
    "founder",
    "headquarter",
    "hq",
    "when was",
    "where is",
    "located",
]
KG_EXTRACT_KEYWORDS = [
    "extract",
    "which companies",
    "which people",
    "entities in",
    "mentioned in",
    "appear in",
    "list the companies",
    "list the people",
    "list all",
    "entit",
    "organization",
    "compan",
    "person",
    "people",
    "acquir",
    "supplier",
    "knowledge graph",
    "parent company",
]

COMPANIES = ["openai", "anthropic", "google", "microsoft", "meta", "apple"]

KG_ATTR_KEYWORDS = {
    "ceo": ["ceo", "chief executive"],
    "founded": ["founded", "founder", "when was"],
    "hq": ["headquarter", "hq", "located", "where is"],
}


def classify_question(question: str) -> Target:
    """Return the backend that should answer this question."""
    q = question.lower()
    if any(kw in q for kw in KG_FACT_KEYWORDS):
        return "ner-kg"
    if any(kw in q for kw in KG_EXTRACT_KEYWORDS):
        return "ner-kg"
    return "rag"


def _find_company(question: str) -> Optional[str]:
    q = question.lower()
    for name in COMPANIES:
        if name in q:
            return name
    return None


def _find_attr(question: str) -> Optional[str]:
    q = question.lower()
    for attr, keywords in KG_ATTR_KEYWORDS.items():
        if any(kw in q for kw in keywords):
            return attr
    return None


async def forward_to_backend(target: Target, question: str, request_id: str) -> dict:
    """Forward the question to the chosen backend; return its JSON.

    If the backend is unreachable (e.g. running the router in isolation
    under pytest, where the Docker-internal hostnames ``rag`` / ``ner-kg``
    don't resolve), return a structured error payload instead of raising, so
    ``/route`` still responds 200 with the routing decision intact. Under
    Docker Compose the hostnames resolve and the real backend JSON flows
    through unchanged.
    """
    headers = {"x-request-id": request_id}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            if target == "rag":
                resp = await client.post(
                    f"{RAG_URL}/rag/answer",
                    json={"question": question},
                    headers=headers,
                )
            else:
                company = _find_company(question)
                attr = _find_attr(question)
                if company and attr:
                    cypher = f"MATCH (c:Company {{name: '{company}'}}) RETURN c.{attr}"
                    resp = await client.post(
                        f"{NER_KG_URL}/kg/query",
                        json={"cypher": cypher},
                        headers=headers,
                    )
                else:
                    resp = await client.post(
                        f"{NER_KG_URL}/extract",
                        json={"text": question},
                        headers=headers,
                    )
            resp.raise_for_status()
            return resp.json()
    except httpx.HTTPError as exc:
        return {"error": "backend_unreachable", "target": target, "detail": str(exc)}


@app.post("/route")
async def route(payload: RouteIn, request: Request) -> dict:
    request_id = request.state.request_id
    target = classify_question(payload.question)
    ROUTING_DECISIONS.labels(target).inc()
    backend_response = await forward_to_backend(target, payload.question, request_id)
    decision = {
        "request_id": request_id,
        "question": payload.question,
        "target": target,
        "ts": time.time(),
    }
    _DECISIONS.append(decision)
    return {"decision": decision, "backend_response": backend_response}


@app.get("/decisions")
def decisions(limit: int = 1000) -> dict:
    return {"decisions": list(_DECISIONS)[-limit:]}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
