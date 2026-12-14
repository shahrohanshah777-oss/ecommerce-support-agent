"""Phase 4 measurement (see ../phase4.md). Run from the repo root: PYTHONPATH=. python docs/deploy/measurements/phase4/span_tree.py"""
import time
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from api import tracing
import api.production as prod
ex = InMemorySpanExporter()
tracing.configure(secret_key=None, project_id=None, endpoint="x", environment="t", release="r", sample_mock=1, daily_limit=99, exporter=ex)
c = TestClient(prod.app)
while c.get("/ready").status_code != 200:
    time.sleep(0.2)
r = c.post("/ask", json={"query": "Can I cancel order NYK-1001?", "session_id": "t"}).json()
tracing.flush()
spans = [s for s in ex.get_finished_spans() if format(s.context.trace_id, "032x") == r["trace_id"]]
kids = {}
for s in spans:
    kids.setdefault(s.parent.span_id if s.parent else None, []).append(s)


def show(pid, d):
    for s in sorted(kids.get(pid, []), key=lambda s: s.start_time):
        print("  " * d + f"{s.name} [{s.attributes.get('langfuse.observation.type')}] {(s.end_time - s.start_time)/1e6:.1f} ms")
        show(s.context.span_id, d + 1)
show(None, 0)
