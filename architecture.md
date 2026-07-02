# Architecture: Monolith vs. Microservice for the Observability Router

## The split

The Module 10 backend was a single FastAPI process that owned everything: entity
extraction, KG lookups, and RAG answering. This stretch decomposes it into three
independently deployed services on a shared Docker Compose network:

- **ner-kg** (`:8101`) — `/extract` and `/kg/query`, the structured-fact path.
- **rag** (`:8102`) — `/rag/answer`, the open-ended grounded-corpus path.
- **router** (`:8100`) — `/route`, a thin front door that classifies each inbound
  question and forwards it to exactly one backend.

The router never answers a question itself. Its whole job is *tool selection*:
a rule-based classifier (`classify_question`) inspects the question for
fact-shaped keywords (`ceo`, `founded`, `hq`, extract/entity phrasing) and sends
those to ner-kg; everything else falls through to rag. On the held-out fixture
this classifier reaches **1.000 accuracy (15/15)**, well past the 0.80 floor,
with an 8/7 split across the two backends — both paths are genuinely exercised.

## What the split bought

**Independent scaling and failure isolation.** ner-kg does regex + dictionary
lookups and returns in single-digit milliseconds; rag does word-overlap
retrieval over a corpus. In a monolith they share a process and a deploy. Split
out, the slow path can be scaled or restarted without touching the fast one, and
a crash in one backend leaves the other serving. The router's graceful
degradation (an unreachable backend returns a structured error rather than
propagating a 500) means a partial outage still yields a routing decision.

**A clean orchestration seam.** The router is the multi-agent scaffold for the
capstone in miniature. Its classification step is exactly an agent's tool-choice
step, and because that choice is a separate service, it can be observed,
logged, and swapped (rules today, a learned classifier later) without rewriting
the backends.

**Per-service observability.** Each service exposes its own `/metrics` in
OpenMetrics format with request counts, error rates, and latency histograms.
`analyze_routing.py` consolidates all three into one report, so per-domain load
is visible instead of hidden inside one monolithic process's aggregate numbers.

**Cross-service correlation.** The router mints a `request_id` (uuid4) per
inbound request and forwards it as the `X-Request-ID` header. Every service
echoes that id on every structured JSON log line it emits, so filtering
`docker compose logs` by a single id surfaces a continuous trace across the
router and its chosen backend — the debuggability that makes an orchestrator
operable in production.

## What the split cost

**Network hops and latency.** A question that was one in-process function call
is now an HTTP round trip: router → backend, over the Docker bridge network,
with JSON serialization at each boundary. The observed router p95 (~250 ms)
sits well above the backends' own ~25 ms precisely because it includes that
forwarding hop. In the monolith this cost was zero.

**Operational surface.** Three Dockerfiles, three health checks, a shared
network, and startup ordering (`router depends_on` both backends being healthy)
now have to be declared and maintained. There are three things to deploy,
three things to monitor, and three things that can be misconfigured instead of
one.

**Duplicated boilerplate.** The request-id middleware, the Prometheus counters
and histograms, and the structured logger are copy-pasted into all three
`app.py` files. In a monolith this instrumentation lived once. The split trades
that DRY-ness for isolation, and keeping the three copies in sync (same metric
names, same header spelling) becomes a discipline the monolith didn't require.

**Distributed failure modes.** New classes of bug appear that a monolith cannot
have: a backend hostname that resolves inside Docker but not from a bare pytest
process, partial outages, and cross-service version skew. The correlation-id
layer exists specifically to make these tractable.

## Verdict for this stack

At this scale — six companies, a tiny corpus, millisecond backends — the
microservice split is not justified on performance or load grounds; a monolith
would be simpler and faster. The split earns its keep as a *learning and
orchestration* scaffold: it forces a clean tool-selection seam, per-domain
observability, and cross-service correlation, which are exactly the patterns the
capstone's multi-agent orchestrator will need. The right read is that we paid a
real latency-and-ops tax now to buy an architecture that scales in
*complexity* (more backends, smarter routing) rather than in raw throughput.