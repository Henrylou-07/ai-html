import hashlib
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parent
BASE_URL = "http://127.0.0.1:18762"
DB_PATH = ROOT.parents[1] / ".runtime" / "smart-edit.sqlite"
CASE_IDS = ["02-name-only-product-data", "04-full-copy-and-layout-combination"]


def sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def persisted_agent(session_id):
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute("SELECT data FROM sessions WHERE id = ?", (session_id,)).fetchone()
    data = json.loads(row[0]) if row else {}
    return data.get("agent", {})


def run_retry(client, case_id):
    case_dir = ROOT / case_id
    case = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    failed_turn = case["turns"][-1]
    sid = case["session_id"]
    original_job = failed_turn["job"]
    original_html = (case_dir / "original.html").read_text(encoding="utf-8")
    version = original_job["snapshot"]["version"]
    trace_before = persisted_agent(sid).get("trace", [])
    started = time.perf_counter()

    response = client.post(
        f"{BASE_URL}/api/sessions/{sid}/jobs/{original_job['id']}/retry", timeout=30
    )
    response.raise_for_status()
    operation = response.json()["operation"]
    confirmation = client.post(
        f"{BASE_URL}/api/sessions/{sid}/confirm",
        json={"operation_id": operation["id"], "html": original_html, "version": version},
        timeout=30,
    )
    confirmation.raise_for_status()
    job_id = confirmation.json()["job_id"]
    deadline = time.monotonic() + 900
    job = None
    while time.monotonic() < deadline:
        result = client.get(f"{BASE_URL}/api/sessions/{sid}/jobs/{job_id}", timeout=30)
        result.raise_for_status()
        job = result.json()
        if job["status"] != "running":
            break
        time.sleep(2)
    else:
        raise TimeoutError(f"Repair retry remained running: {case_id} / {job_id}")

    elapsed = round(time.perf_counter() - started, 3)
    repair = (job.get("snapshot") or {}).get("repair") or {}
    candidate = job.get("result_html") or repair.get("previous_candidate")
    if candidate:
        name = "retry-result.html" if job["status"] == "succeeded" else "retry-failed-candidate.html"
        (case_dir / name).write_text(candidate, encoding="utf-8")
    agent = persisted_agent(sid)
    trace_after = agent.get("trace", [])
    applied = bool(
        job["status"] == "succeeded"
        and agent.get("html") == job.get("result_html")
        and agent.get("version") == version + 1
    )
    record = {
        "case_id": case_id,
        "retry_job_id": job_id,
        "retry_of": original_job["id"],
        "status": job["status"],
        "error": job.get("error"),
        "elapsed_seconds": elapsed,
        "applied_to_isolated_session": applied,
        "original_html_sha256": sha(original_html),
        "result_html_sha256": sha(job["result_html"]) if job.get("result_html") else None,
        "candidate_html_bytes": len(candidate.encode("utf-8")) if candidate else 0,
        "repair_errors": repair.get("previous_errors", []),
        "tool_trace": trace_after[len(trace_before):],
        "operation": operation,
    }
    (case_dir / "repair-retry.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({k: record[k] for k in (
        "case_id", "status", "elapsed_seconds", "applied_to_isolated_session",
        "error", "tool_trace"
    )}, ensure_ascii=False), flush=True)
    return record


def main():
    health = httpx.get(f"{BASE_URL}/api/health", timeout=15).json()
    if health.get("status") != "ok" or not health.get("configured"):
        raise SystemExit(f"Backend/model is not ready: {health}")
    output = {
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "runtime": "real retry through the confirmed immutable snapshot; live configured Agent tools/models; no mocks",
        "health": health,
        "retries": [],
    }
    with httpx.Client(timeout=httpx.Timeout(connect=20, read=None, write=60, pool=20)) as client:
        for case_id in CASE_IDS:
            output["retries"].append(run_retry(client, case_id))
    output["passed"] = sum(
        r["status"] == "succeeded" and r["applied_to_isolated_session"] for r in output["retries"]
    )
    output["total"] = len(output["retries"])
    (ROOT / "repair-retries.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"REPAIR RETRIES {output['passed']}/{output['total']}", flush=True)


if __name__ == "__main__":
    main()
