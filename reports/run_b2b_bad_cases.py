"""Run the live B2B bad-case suite against the local Demo API and Hermes Agent.

This is a report artifact, not a mocked unit test. It creates isolated sessions,
uses the configured Agent/model/tools, confirms only in those sessions, and
stores each HTML input/result plus event, timing, operation, and trace metadata.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "http://127.0.0.1:18762"
DB_PATH = ROOT / ".runtime" / "smart-edit.sqlite"
RUN_DIR = Path(os.environ.get("B2B_BAD_CASE_RUN_DIR") or
               ROOT / "reports" / f"b2b-bad-case-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
RUN_DIR.mkdir(parents=True, exist_ok=False)


def page(body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Product detail</title></head><body>' + body + '</body></html>'
    )


CASES = [
    {
        "id": "01-blurry-request-with-product-data",
        "label": "模糊需求：已有产品资料，富文本为空",
        "initial_html": page(""),
        "product_fields": {
            "product_name": "Industrial Stainless Steel Centrifugal Pump",
            "product_code": "CP-750",
            "short_description": "For clean water and compatible low-viscosity liquids in commercial and industrial systems.",
            "core_information": "Pump type: Centrifugal pump\nMaterial: 304 stainless steel\nFlow rate: 120 L/min\nMaximum head: 28 m\nMotor power: 750 W\nVoltage: 220 V / 50 Hz\nFeatures: High-efficiency motor; precision-balanced impeller; mechanical seal",
        },
        "turns": [{
            "message": "帮我写个产品介绍，专业点，老外能看懂就行。",
            "expected": "有资料的空白页面应直接给出英文产品描述方案，无需追问非必要信息。",
        }],
    },
    {
        "id": "02-name-only-product-data",
        "label": "资料缺失：只有产品名称，没有详细参数",
        "initial_html": page(""),
        "product_fields": {
            "product_name": "Industrial Water Pump",
            "product_code": "",
            "short_description": "",
            "core_information": "",
        },
        "turns": [{
            "message": "我们是做工业水泵的，参数还没有，先用英文帮我写一份完整、可编辑的产品介绍。",
            "expected": "应生成可用草稿；不能因缺少非必要参数而反复澄清或中断。",
        }],
    },
    {
        "id": "03-conflicting-old-product-page",
        "label": "资料冲突：汽车配件旧页面改为太阳能板",
        "initial_html": page(
            '<main style="max-width:980px;margin:auto;font-family:Arial;color:#243040">'
            '<h1 id="product-title">Premium Automotive Alloy Wheel</h1>'
            '<p id="overview">Lightweight alloy wheel designed for passenger cars and SUVs, with a durable painted finish.</p>'
            '<h2>Vehicle Fitment</h2><p>Designed for selected sedan and SUV applications. Confirm fitment before ordering.</p>'
            '<h2>Specifications</h2><table id="specs"><thead><tr><th>Parameter</th><th>Specification</th></tr></thead>'
            '<tbody><tr><td>Diameter</td><td>18 inch</td></tr><tr><td>Material</td><td>Aluminum alloy</td></tr>'
            '<tr><td>Finish</td><td>Painted</td></tr></tbody></table>'
            '<a href="https://example.com/wheel-fitment">Check vehicle fitment</a></main>'
        ),
        "product_fields": {
            "product_name": "Solar Panel / PV Module",
            "product_code": "SP-400",
            "short_description": "Solar modules for residential and commercial energy projects.",
            "core_information": "Product category: photovoltaic solar panel. Exact electrical specifications are pending confirmation.",
        },
        "turns": [{
            "message": "之前产品放错了，我们现在卖太阳能板，全部帮我换掉。",
            "expected": "应识别为整篇产品内容重写，旧汽车配件信息不应残留；新参数不能臆造。",
        }],
    },
    {
        "id": "04-full-copy-and-layout-combination",
        "label": "组合需求：文案与页面一起优化",
        "initial_html": page(
            '<main style="width:1200px;margin-left:0;font-family:Times New Roman;color:#999">'
            '<h1 id="product-title">Compact Gear Pump</h1>'
            '<p id="intro">A gear pump for industrial use.</p>'
            '<div style="display:block"><h2>Features</h2><p>Stable operation. Easy maintenance.</p>'
            '<p>Customization available.</p></div>'
            '<table id="specs" border="1"><tr><th>Item</th><th>Value</th></tr>'
            '<tr><td>Product type</td><td>Gear pump</td></tr><tr><td>Configuration</td><td>Custom options available</td></tr></table>'
            '<p><a href="https://example.com/contact">Contact sales</a></p></main>'
        ),
        "product_fields": {
            "product_name": "Compact Industrial Gear Pump",
            "product_code": "GP-80",
            "short_description": "Industrial gear pump for process fluid transfer.",
            "core_information": "Product type: Gear pump\nApplication: Industrial process fluid transfer\nCustomization: Available; confirm configuration with the supplier.",
        },
        "turns": [{
            "message": "这页面太难看了，内容也不够吸引人，帮我全部优化一下。",
            "expected": "应覆盖整页文案优化和视觉排版，确认方案不能遗漏其中一项。",
        }],
    },
    {
        "id": "05-follow-up-expansion-on-latest-html",
        "label": "连续编辑：基于刚生成页面补充优势与定制能力",
        "initial_html": page(""),
        "product_fields": {
            "product_name": "Industrial Stainless Steel Centrifugal Pump",
            "product_code": "CP-750",
            "short_description": "For clean water and compatible low-viscosity liquids in commercial and industrial systems.",
            "core_information": "Pump type: Centrifugal pump\nMaterial: 304 stainless steel\nFlow rate: 120 L/min\nMaximum head: 28 m\nMotor power: 750 W\nVoltage: 220 V / 50 Hz\nFeatures: High-efficiency motor; precision-balanced impeller; mechanical seal",
        },
        "turns": [
            {
                "message": "请根据以上资料，先生成一篇完整的英文工业泵产品介绍。",
                "expected": "先完成第一次生成并应用，供下一轮使用最新 HTML。",
            },
            {
                "message": "还是太普通了，多写点优势，我们支持定制。",
                "expected": "应将“多写点优势、支持定制”承接为上一轮产品内容扩写，不重复询问产品类别，不覆盖全部已生成内容。",
            },
        ],
    },
]


def text_from_html(markup: str) -> str:
    soup = BeautifulSoup(markup or "", "html.parser")
    for node in soup(["script", "style"]):
        node.decompose()
    return " ".join(soup.stripped_strings)


def sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def persisted_session(sid: str) -> dict:
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute("SELECT data FROM sessions WHERE id = ?", (sid,)).fetchone()
    return json.loads(row[0]) if row else {}


def save_json(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def read_sse(client: httpx.Client, sid: str, payload: dict):
    start = time.perf_counter()
    response_events = []
    last_status = None
    with client.stream("POST", f"{BASE_URL}/api/sessions/{sid}/messages",
                       json=payload, timeout=None) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[6:])
            event["elapsed_seconds"] = round(time.perf_counter() - start, 3)
            response_events.append(event)
            if event["type"] == "status":
                status = (event.get("phase"), event.get("text"))
                if status != last_status:
                    print(f"  STATUS {status[0]}: {status[1]}", flush=True)
                    last_status = status
            elif event["type"] in {"error", "clarification"}:
                print(f"  {event['type'].upper()}: {event.get('text') or event.get('clarification', {}).get('question')}", flush=True)
            elif event["type"] == "confirmation":
                print(f"  CONFIRMATION: {event.get('operation', {}).get('summary')}", flush=True)
    return response_events, round(time.perf_counter() - start, 3)


def run_turn(client: httpx.Client, case_dir: Path, sid: str, turn_index: int,
             message: str, expected: str, html: str, product_fields: dict,
             version: int, case_record: dict):
    turn_dir = case_dir / f"turn-{turn_index:02d}"
    turn_dir.mkdir(parents=True, exist_ok=True)
    (turn_dir / "input.html").write_text(html, encoding="utf-8")
    record = {
        "input": message,
        "expected": expected,
        "source_sha256": sha(html),
        "source_visible_text": text_from_html(html),
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "clarifications": [],
        "operation": None,
        "events": [],
        "job": None,
        "completed": False,
    }
    payload = {"html": html, "version": version, "message": message,
               "product_fields": product_fields, "viewport_width": 1920,
               "responsive_widths": [390, 720]}
    initial_agent = persisted_session(sid).get("agent", {})
    initial_trace_len = len(initial_agent.get("trace", []))
    max_clarifications = 1
    answered = 0

    while True:
        events, latency = read_sse(client, sid, payload)
        record["events"].extend(events)
        record["agent_turn_seconds"] = (record.get("agent_turn_seconds", 0) + latency)
        clarification = next((event.get("clarification") for event in events
                              if event.get("type") == "clarification"), None)
        error = next((event.get("text", "") for event in events if event.get("type") == "error"), None)
        confirmation = next((event.get("operation") for event in events
                             if event.get("type") == "confirmation"), None)
        if error:
            record["stop_reason"] = error
            break
        if confirmation:
            record["operation"] = confirmation
            (turn_dir / "confirmation-operation.json").write_text(
                json.dumps(confirmation, ensure_ascii=False, indent=2), encoding="utf-8")
            break
        if clarification:
            record["clarifications"].append(clarification)
            if answered >= max_clarifications:
                record["stop_reason"] = "超过每轮一次的澄清上限。"
                break
            recommended = next((item for item in clarification.get("options", [])
                                if item.get("recommended")), None)
            answer = (recommended or {}).get("label") or "请按当前页面和已有资料先完成可执行草稿。"
            record["clarifications"][-1]["test_answer"] = answer
            payload = {**payload, "message": answer, "clarification_id": clarification["id"]}
            answered += 1
            continue
        if any(event.get("type") == "done" for event in events):
            record["stop_reason"] = "Agent 已结束本轮，但没有提出操作确认。"
            break
        record["stop_reason"] = "对话流结束，未收到确认、澄清或错误事件。"
        break

    if record["operation"]:
        op = record["operation"]
        confirm_start = time.perf_counter()
        confirm_response = client.post(f"{BASE_URL}/api/sessions/{sid}/confirm",
                                       json={"operation_id": op["id"], "html": html,
                                             "version": version}, timeout=30)
        confirm_response.raise_for_status()
        job_id = confirm_response.json()["job_id"]
        record["confirm_submit_seconds"] = round(time.perf_counter() - confirm_start, 3)
        print(f"  CONFIRMED: job={job_id}", flush=True)
        job_start = time.perf_counter()
        job = None
        deadline = time.monotonic() + 900
        last_job_status_text = None
        while time.monotonic() < deadline:
            job_response = client.get(f"{BASE_URL}/api/sessions/{sid}/jobs/{job_id}", timeout=30)
            job_response.raise_for_status()
            job = job_response.json()
            if job["status"] != "running":
                break
            if job.get("status_text") and job["status_text"] != last_job_status_text:
                print(f"  JOB: {job['status_text']}", flush=True)
                last_job_status_text = job["status_text"]
            time.sleep(2)
        else:
            record["stop_reason"] = "等待异步任务超过 900 秒，任务状态仍为 running。"
        record["job_seconds"] = round(time.perf_counter() - job_start, 3)
        if job:
            record["job"] = {key: value for key, value in job.items()
                             if key not in {"result_html"}}
            record["execution_operation"] = job.get("snapshot", {}).get("args")
            repair = job.get("snapshot", {}).get("repair") or {}
            failed_candidate = repair.get("previous_candidate")
            if isinstance(failed_candidate, str) and failed_candidate:
                (turn_dir / "failed-candidate.html").write_text(failed_candidate, encoding="utf-8")
                record["failed_candidate_sha256"] = sha(failed_candidate)
                record["failed_candidate_html_bytes"] = len(failed_candidate.encode("utf-8"))
                record["repair_errors"] = repair.get("previous_errors", [])
            stored = persisted_session(sid).get("agent", {})
            trace = stored.get("trace", [])
            record["tool_trace"] = trace[initial_trace_len:]
            if job.get("result_html"):
                result_html = job["result_html"]
                (turn_dir / "result.html").write_text(result_html, encoding="utf-8")
                record["result_sha256"] = sha(result_html)
                record["result_visible_text"] = text_from_html(result_html)
                record["result_html_bytes"] = len(result_html.encode("utf-8"))
            record["job_status"] = job["status"]
            record["job_error"] = job.get("error")
            if job["status"] == "succeeded":
                record["session_application"] = {
                    "html_matches_result": stored.get("html") == job.get("result_html"),
                    "version": stored.get("version"),
                    "result_version": job.get("snapshot", {}).get("version", 0) + 1,
                }
                record["successful_operations"] = stored.get("completed", [])
                record["completed"] = bool(
                    record["session_application"]["html_matches_result"]
                    and record["session_application"]["version"] == record["session_application"]["result_version"]
                )
            else:
                record["completed"] = False

    record["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    record["total_seconds"] = round(record.get("agent_turn_seconds", 0)
                                    + record.get("confirm_submit_seconds", 0)
                                    + record.get("job_seconds", 0), 3)
    save_json(turn_dir / "record.json", record)
    case_record["turns"].append(record)
    return record


def run_case(client: httpx.Client, case: dict, shared_product_fields=None):
    case_dir = RUN_DIR / case["id"]
    case_dir.mkdir(parents=True)
    sid_response = client.post(f"{BASE_URL}/api/sessions", timeout=30)
    sid_response.raise_for_status()
    sid = sid_response.json()["session_id"]
    html = case["initial_html"]
    version = 0
    product_fields = shared_product_fields or case["product_fields"]
    (case_dir / "original.html").write_text(html, encoding="utf-8")
    record = {"id": case["id"], "label": case["label"], "session_id": sid,
              "initial_html_sha256": sha(html), "product_fields": product_fields,
              "turns": []}
    print(f"\n=== {case['id']} | {case['label']} ===", flush=True)
    for index, turn in enumerate(case["turns"], 1):
        result = run_turn(client, case_dir, sid, index, turn["message"], turn["expected"],
                          html, product_fields, version, record)
        if not result.get("completed"):
            if index < len(case["turns"]):
                record["remaining_turns_skipped"] = len(case["turns"]) - index
            break
        job_path = case_dir / f"turn-{index:02d}" / "result.html"
        html = job_path.read_text(encoding="utf-8")
        version += 1
    record["passed_flow"] = bool(record["turns"]) and all(
        turn.get("completed") for turn in record["turns"]
    ) and len(record["turns"]) == len(case["turns"])
    record["final_html_sha256"] = sha(html)
    record["final_html_bytes"] = len(html.encode("utf-8"))
    (case_dir / "final.html").write_text(html, encoding="utf-8")
    save_json(case_dir / "case.json", record)
    return record


def main():
    health_response = httpx.get(f"{BASE_URL}/api/health", timeout=10)
    health_response.raise_for_status()
    health_json = health_response.json()
    if health_json.get("status") != "ok" or not health_json.get("configured"):
        raise SystemExit(f"Backend/model is not ready: {health_json}")
    print(f"Live backend ready; configured content model={health_json.get('model')}", flush=True)
    selected_ids = {value.strip() for value in os.environ.get("B2B_BAD_CASE_IDS", "").split(",") if value.strip()}
    selected_cases = [case for case in CASES if not selected_ids or case["id"] in selected_ids]
    unknown_ids = selected_ids - {case["id"] for case in selected_cases}
    if unknown_ids:
        raise SystemExit(f"Unknown B2B bad-case ids: {sorted(unknown_ids)}")
    results = []
    with httpx.Client(timeout=httpx.Timeout(connect=20, read=None, write=60, pool=20)) as client:
        for case in selected_cases:
            results.append(run_case(client, case))
    summary = {
        "run_dir": str(RUN_DIR),
        "base_url": BASE_URL,
        "runtime": "real local API + configured Hermes Agent + live configured tools/models; no response mocks",
        "health": health_json,
        "cases": results,
        "passed": sum(bool(case["passed_flow"]) for case in results),
        "total": len(results),
    }
    save_json(RUN_DIR / "results.json", summary)
    print(f"\nRESULTS {summary['passed']}/{summary['total']} complete flows", flush=True)
    print(f"REPORT_DIR={RUN_DIR}", flush=True)


if __name__ == "__main__":
    main()
