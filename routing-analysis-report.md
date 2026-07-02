# Multi-Service Routing Analysis Report

## Routing Accuracy
- Accuracy: **1.000** (15/15 correct)
- Required floor: 0.80  PASS

## Per-Service Metrics

| Service | Requests | Errors | Error Rate | p95 Latency |
|---|---|---|---|---|
| router | 134 | 0 | 0.00% | 250.0 ms |
| ner-kg | 129 | 0 | 0.00% | 25.0 ms |
| rag | 127 | 0 | 0.00% | 25.0 ms |

## Routing Pattern

- `ner-kg`: 8/15 (53.3%)
- `rag`: 7/15 (46.7%)

## Cross-Service Correlation

Each `/route` call generates a `request_id` (e.g. `7e2618b2-d5b1-4052-ace5-cef24d378f4d`) that the router forwards to the chosen backend via the `X-Request-ID` header. Both the router and the downstream service emit a structured JSON log line containing that same `request_id`, so filtering `docker compose logs` by any single request-id surfaces the full cross-service trace for that request.

