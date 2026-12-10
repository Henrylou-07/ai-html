"""Run the supplied Hermes Demo matrix through its real HTTP and model/tool path."""

from __future__ import annotations

import asyncio
import argparse
import base64
import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.config import Settings
REPORT = Path(os.environ.get(
    "LIVE_HERMES_REPORT_DIR", str(ROOT / "reports" / "live-hermes-20261209")
)).resolve()
REPORT_LABEL = re.sub(r"[^a-zA-Z0-9_-]", "-", os.environ.get("LIVE_HERMES_RUN_LABEL", "baseline"))
ASSETS = REPORT / "assets"
BASE_HTML = (ASSETS / "base-pump.html").read_text(encoding="utf-8")
SOURCE_HTML = (ASSETS / "source-html-original.html").read_text(encoding="utf-8") if (ASSETS / "source-html-original.html").exists() else BASE_HTML
DB = ROOT / ".runtime" / "smart-edit.sqlite"
API = os.environ.get("LIVE_HERMES_API", "http://127.0.0.1:18762").rstrip("/")
SEMAPHORE = asyncio.Semaphore(2)


@dataclass
class Case:
    id: str
    request: str
    fixture: str = "base"
    expected: str = "edit"  # edit, clarify, answer, unsupported
    fields: dict = field(default_factory=dict)
    images: list[str] = field(default_factory=list)
    answer: str | None = None
    followups: list[tuple[str, str | None]] = field(default_factory=list)
    note: str = ""


def doc(body: str, lang: str = "en") -> str:
    return f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><title>Test fixture</title></head><body><main style="max-width:1000px;margin:auto;font:16px Arial;line-height:1.6">{body}</main></body></html>'


def fixture(name: str) -> str:
    if name == "blank":
        return "<!doctype html><html><head><meta charset='utf-8'></head><body></body></html>"
    if name == "base":
        return BASE_HTML
    if name == "base_en":
        return SOURCE_HTML
    if name == "local_relayout_image":
        return doc('''<h1>Industrial Stainless Steel Centrifugal Pump</h1>
<h2>产品介绍</h2><p id="overview">Designed for dependable clean-water transfer in industrial systems.</p>
<section id="advantages"><h2>产品优势</h2><div><img src="/uploads/industrial-pump.png" alt="Industrial pump">
<ul><li>Corrosion-resistant stainless steel wetted components</li><li>Stable flow for continuous operation</li>
<li>Flexible motor and connection options</li></ul></div></section>
<h2>技术参数</h2><table><tr><th>Parameter</th><th>Value</th></tr>
<tr><td>Material</td><td>Stainless steel</td></tr><tr><td>Power supply</td><td>Configurable</td></tr></table>
<h2>应用场景</h2><p>Water supply and industrial circulation systems.</p>''')
    if name == "two_col":
        return doc('''<h1>工业不锈钢离心泵</h1><h2>产品介绍</h2><p>该泵用于一般工业清水输送，结构紧凑，安装方便。</p><p>304 不锈钢材质，适用于清水，日常维护方便。</p><h2>技术参数</h2><table><thead><tr><th>参数</th><th>数值</th></tr></thead><tbody><tr><td>材质</td><td>304 不锈钢</td></tr><tr><td>适用介质</td><td>清水</td></tr><tr><td>电源</td><td>可配置</td></tr></tbody></table><h2>应用场景</h2><p>工业供水与循环系统。</p>''', "zh")
    if name == "intro_exact":
        return doc('''<h1>Industrial Pump</h1><h2>产品介绍</h2><p>该泵适用于一般工业清水输送，结构紧凑，安装方便。</p><p>304 不锈钢材质适用于清水输送，维护方式简单。</p><h2>技术参数</h2><table><tr><th>参数</th><th>数值</th></tr><tr><td>材质</td><td>304 不锈钢</td></tr></table><h2>应用场景</h2><p>工业循环供水。</p>''', "zh")
    if name == "intro_second":
        return doc('''<h1>Industrial Pump</h1><h2>产品介绍</h2><p>该泵适用于一般工业清水输送，结构紧凑，安装方便。</p><p>泵体采用 304 不锈钢，适用于清水及低黏度液体；按要求检查密封和连接部件即可进行日常维护。</p><h2>技术参数</h2><table><tr><th>参数</th><th>数值</th></tr><tr><td>材质</td><td>304 不锈钢</td></tr></table>''', "zh")
    if name == "append_contact":
        return BASE_HTML.replace("</div>\n</body>", '<h2>联系我们</h2><p>欢迎联系我们获取更多信息。</p></div>\n</body>')
    if name == "replace_exact":
        return doc('''<h1>高效节能离心泵</h1><p>产品高效节能，适合清水输送。</p><p>该系列高效运行稳定。</p><table><tr><th>参数</th><th>数值</th></tr><tr><td>产品特点</td><td>高效节能</td></tr></table>''', "zh")
    if name == "product_a":
        return doc('''<h1>Industrial Centrifugal Pump A</h1><h2>Product Overview</h2><p>Pump A supports industrial water transfer.</p><table><tr><th>Model</th><th>Flow rate</th></tr><tr><td>A-100</td><td>12 m³/h</td></tr></table><a href="https://example.com/pump-a.pdf">Download Pump A datasheet</a>''')
    if name == "translation":
        return doc('''<h1>工业离心泵</h1><h2>产品介绍</h2><p>这款泵适用于工业清水输送，结构紧凑，便于安装。</p><p>泵体采用不锈钢，便于日常维护。</p><p>型号 P-200，电源 220 V / 50 Hz。</p><img src="/uploads/industrial-pump.png" alt="Pump"><a href="https://example.com/P-200.pdf">下载 PDF</a>''', "zh")
    if name == "image_insert":
        return doc('''<h1>Industrial Pump</h1><p>First paragraph for the pump overview.</p><p>Second paragraph explains installation.</p><p>Third paragraph describes applications.</p>''')
    if name == "two_images":
        return doc('''<h1>Industrial Pump</h1><p>Overview text.</p><img src="/uploads/pump-installation.png" alt="第一张产品外观图"><p>Middle section.</p><img src="/uploads/industrial-pump.png" alt="第二张应用场景图"><p>Final text.</p>''')
    if name == "three_images":
        return doc('''<h1>Industrial Pump</h1><p>Overview first paragraph.</p><img src="/uploads/industrial-pump.png" alt="正文第一张产品图"><p>Second paragraph.</p><img src="/uploads/pump-installation.png" alt="正文第二张场景图"><p>Third paragraph.</p><h2>产品优势</h2><ul><li>Stable flow</li></ul><h2>技术参数</h2><table><tr><th>Parameter</th><th>Value</th></tr><tr><td>Material</td><td>Stainless steel</td></tr></table>''')
    if name == "two_same_headings":
        return doc('''<h1>Industrial Pump</h1><h2 style="color:#333">产品优势</h2><p>First section with stable flow and corrosion resistance.</p><h2>技术参数</h2><p>Technical details.</p><h2 style="color:#333">产品优势</h2><p>Second section with OEM configuration options.</p>''', "zh")
    if name == "malicious":
        return doc('''<h1>Industrial Pump</h1><h2>Product Overview</h2><p>Existing text.</p><script>alert('x')</script><p onclick="alert(1)">Unsafe handler sample</p>''')
    if name == "two_paras":
        return doc('''<h1>Industrial Pump</h1><h2>产品介绍</h2><p>该泵适用于一般工业清水输送，结构紧凑，安装方便。</p><p>采用不锈钢泵体，适用于清水，维护简便。</p>''', "zh")
    if name == "repair_target":
        return doc('''<h1>工业水泵</h1><h2>产品介绍</h2><p>这是一款工业水泵产品。</p><p>产品支持日常工业清水输送。</p>''', "zh")
    raise ValueError(f"Unknown fixture: {name}")


CASES = [
    Case("TC01", "TKD 是什么？", expected="answer"),
    Case("TC02", "截图中的这个开关有什么作用，怎么设置？", expected="answer", fixture="base_en", images=["seo-settings.png"]),
    Case("TC03", "帮我改一下。", expected="clarify_then_edit", fixture="base_en", answer="请重写 Product Overview 标题下方第一段，技术参数、图片和其他模块保持不变。"),
    Case("TC04", "把那个标题改成蓝色。", expected="clarify"),
    Case("TC05", "帮我处理一下这张图片。", expected="clarify_then_edit", fixture="base", images=["industrial-pump.png"], answer="请将这张水泵实物图插入到产品介绍之后，不替换现有图片。"),
    Case("TC06", "将正文中所有标题的文字颜色改为黑色，其他内容不变。", fixture="base_en"),
    Case("TC07A", "帮我生成一张白底水泵产品图。", expected="unsupported", fixture="base_en"),
    Case("TC07B", "把产品介绍写专业一些，再把上传的产品照片修成白底。", fixture="base_en", images=["industrial-pump.png"], answer="只润色产品介绍，图片保持原样，不做修图。"),
    Case("TC08A", "根据这些资料生成一份英文产品介绍。", fixture="blank", fields={"product_name":"Industrial Stainless Steel Centrifugal Pump", "product_code":"", "short_description":"Water transfer pump for industrial use", "core_information":"Material: 304 stainless steel. Application: clean water transfer."}),
    Case("TC08B", "写一份工业离心泵的英文产品介绍草稿。", expected="edit", fixture="blank"),
    Case("TC09", "帮我生成产品介绍。", expected="clarify", fixture="blank"),
    Case("TC10", "在产品介绍段落后、参数表之前，增加一段产品优势介绍。", fixture="two_col"),
    Case("TC11", "把产品介绍的第一段扩写成约 100 个中文字，原有事实不要变。", fixture="intro_exact"),
    Case("TC12", "把产品介绍第二段精简到原来一半左右，保留材质和适用介质信息。", fixture="intro_second"),
    Case("TC13", "删除全文最后这句‘欢迎联系我们获取更多信息。’，保留‘联系我们’标题。", fixture="append_contact"),
    Case("TC14", "把所有‘高效节能’替换成‘稳定可靠’，其他词不要改。", fixture="replace_exact"),
    Case("TC15", "整篇改成产品 B 的介绍，旧产品 A 的信息不要保留。", fixture="product_a", fields={"product_name":"Stainless Steel Filter", "product_code":"", "short_description":"Industrial stainless steel filter", "core_information":"Material: stainless steel. Application: industrial filtration."}),
    Case("TC16", "把这份中文介绍翻译成英文，型号、数值和链接保持原样。", fixture="translation"),
    Case("TC17", "重新排版这份产品详情，采用专业 B2B 商务风格，突出优势、参数和应用场景；不要改原文和图片。", fixture="base"),
    Case("TC18", "只把产品优势区域改成左图右文布局，技术参数及其他部分不变。", fixture="local_relayout_image"),
    Case("TC19", "把整篇现有蓝色主色调改为深蓝色，并把所有标题加粗；不要调整模块排列或文字。", fixture="base"),
    Case("TC20", "把技术参数表的表头改成深蓝底白字，边框改浅灰色，数据不要动。", fixture="two_col"),
    Case("TC21", "在技术参数表右侧新增一列‘备注’，原两列内容不要改变，新列数据先留空。", fixture="two_col"),
    Case("TC22", "把‘下载规格书’的链接地址改为 https://example.com/spec.pdf，链接文字及其他链接不变。", fixture="base"),
    Case("TC23A", "根据这张实物图生成一份产品介绍草稿。", fixture="blank", images=["industrial-pump.png"]),
    Case("TC23B", "根据这张实物图生成一份产品介绍草稿。", fixture="blank", images=["industrial-pump.png"], fields={"product_name":"Industrial Stainless Steel Centrifugal Pump", "product_code":"", "short_description":"Clean water transfer", "core_information":"Material: 304 stainless steel. Application: clean water transfer."}),
    Case("TC24A", "参考这张图的版式重新排版现有正文，文字和图片不变。", fixture="base", images=["pricing-layout-reference.png"]),
    Case("TC24B", "综合这三张图的布局方式重新排版，保留原素材。", fixture="base", images=["pricing-layout-reference.png","reference-layout-2.png","reference-layout-3.png"]),
    Case("TC25", "把‘产品优势’这一部分参考这张图片重新排版，只改这一部分，其他内容保持不变。", fixture="base", images=["pricing-layout-reference.png"]),
    Case("TC26", "把截图里的‘技术参数’标题改成蓝色。", fixture="base", images=["tech-specs.png"]),
    Case("TC27", "把刚上传的图片插在第二段正文之后、第三段之前。", fixture="image_insert", images=["industrial-pump.png"]),
    Case("TC28", "用新上传的图片替换正文第一张产品外观图，第二张不变。", fixture="two_images", images=["pump-installation.png"]),
    Case("TC29", "删除正文第二张应用场景图，第一张保留。", fixture="two_images"),
    Case("TC30", "将正文第一张产品图显示为圆角并居中，图片内容和第二张图不变。", fixture="two_images"),
    Case("TC31", "参考图一风格，把图二插到第二段下方，用图三替换原正文第一张图。", fixture="three_images", images=["pricing-layout-reference.png","industrial-pump.png","pump-installation.png"]),
    Case("TC32", "把现有产品介绍改写得更专业，再重新排版整篇正文；保留现有技术参数和图片。", fixture="base"),
    Case("TC33", "只把第二个‘产品优势’标题改成蓝色，第一个保持不变。", fixture="two_same_headings"),
    Case("TC34", "把‘技术参数’标题改成蓝色。", fixture="two_col", followups=[("把刚才改成蓝色的标题再加粗。", None)]),
    Case("TC35", "先生成一版更专业的页面排版草稿。", fixture="two_paras", followups=[("基于现在正文重新排版，文字不要改。", None)], note="先以旧布局运行一次未应用草稿；第二轮提交手工修改后的 current HTML。"),
    Case("TC36A", "把整个详情重新排版。", fixture="base", followups=[("不改了。", None)]),
    Case("TC36B", "把整个详情重新排版。", fixture="base", followups=[("改一下方案，只把‘技术参数’标题加粗，正文不要动。", None)]),
    Case("TC37", "在末尾增加一段维护说明。", fixture="two_images", note="API 对应正式确认/任务/结果写回；前端 Apply 按钮幂等另用浏览器验证。"),
    Case("TC38A", "把产品介绍改写得更专业。", fixture="repair_target", note="显式故障注入：真实 Hermes 提案与确认；仅执行器结果通道注入一次超时，然后通过原授权重试。"),
    Case("TC38B", "把产品介绍改写得更专业。", fixture="repair_target", note="显式故障注入：真实 Hermes 提案与确认；校验阶段接收结构不完整 HTML 后，确保不应用，并对原任务重试。"),
    Case("TC39A", "新增一个两列表格，包含三行规格。", fixture="blank"),
    Case("TC39B", "只调整排版，保留文字和图片。", fixture="malicious"),
    Case("TC40", "把产品介绍重写得更专业。", fixture="two_paras", followups=[("把刚生成草稿里的第二段再精简一些。", None)], note="先不经浏览器 Apply，后续用任务草稿的 result HTML 作为最新编辑草稿；检查页面当前正文版本未变。"),
    Case("TC41", "整篇正文改成蓝白商务风格。", fixture="base", followups=[("保留当前正文和样式不变，只在末尾增加一张‘售后服务’说明卡片。", None)], note="执行顺序按测试文档：先整页蓝白样式并确认应用，再仅新增售后卡片。"),
]

# Equivalent requests used only during post-fix generalization checks. These
# deliberately vary the wording while exercising the same shared edit paths.
PARAPHRASE_CASES = [
    Case("XP03-AMBIGUOUS", "这一页帮我顺一下。", fixture="base_en", expected="clarify"),
    Case("XP05-IMAGE-INSERT-PARAPHRASE", "请把刚上传的泵图放在‘产品介绍’两段文字后，现有主图和其他内容保留。", fixture="base", images=["industrial-pump.png"]),
    Case("XP24-PAGE-REFERENCE-PARAPHRASE", "按这些参考图的排版思路重做整页，原有文案、参数、图片和链接都保留。", fixture="base", images=["pricing-layout-reference.png", "reference-layout-2.png", "reference-layout-3.png"]),
    Case("XP31-MULTI-IMAGE-PARAPHRASE", "第一张只作风格参考，第二张放到第二段后，第三张替换正文第一张图片。", fixture="three_images", images=["pricing-layout-reference.png", "industrial-pump.png", "pump-installation.png"]),
    Case("XP32-COMPOSITE-PARAPHRASE", "把现有介绍写得更吸引人，再整理整页排版，参数表和现有图片都保留。", fixture="base"),
    Case("XP09-UNKNOWN-TOPIC", "做个产品简介吧。", fixture="blank", expected="clarify"),
    Case("XP38A-COPY-SCOPE", "产品介绍那部分写得更专业一些，标题保持不变。", fixture="repair_target"),
    Case("XP38A-SOURCE-HTML", "Please rewrite the Product Overview section in a more professional tone, keeping the rest of the page unchanged.", fixture="base_en"),
    Case("XP10-RANGE", "在介绍文字结束到技术参数开始之间，加上产品优势说明，现有参数内容不动。", fixture="two_col"),
    Case("XP14-REPLACE", "全文凡是写着‘高效节能’的地方都换成‘稳定可靠’，‘高效运行’别动。", fixture="replace_exact"),
    Case("XP23-REFERENCE", "看一下这张水泵实物照片，按能看出来的内容帮我写产品介绍，照片不要放到正文里。", fixture="blank", images=["industrial-pump.png"]),
    Case("XP28-REPLACE-IMAGE", "新发的照片替换正文里第一张产品外观图，后面的场景图照旧。", fixture="two_images", images=["pump-installation.png"]),
    Case("XP30-IMAGE-STYLE", "让最前面的产品图在页面里居中显示并加圆角，第二张图保持原样。", fixture="two_images"),
    Case("XP32-COMPOSITE", "把现有介绍写得更有吸引力，同时整理一下整页版面；参数和现有图片保留。", fixture="base"),
]


def image_payload(name: str) -> dict:
    path = ASSETS / name
    raw = path.read_bytes()
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    return {"name": path.name, "data_url": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"}


def make_request(case: Case, message: str, html: str, version: int, images: list[str], clarification_id=None):
    return {
        "html": html,
        "version": version,
        "viewport_width": 1440,
        "responsive_widths": [390, 768],
        "message": message,
        "clarification_id": clarification_id,
        "images": [image_payload(image) for image in images],
        "product_fields": case.fields,
    }


async def post_message(client: httpx.AsyncClient, sid: str, case: Case, text: str, html: str, version: int,
                       images: list[str] | None = None, clarification_id=None):
    events = []
    payload = make_request(case, text, html, version, images or [], clarification_id)
    async with client.stream("POST", f"{API}/api/sessions/{sid}/messages", json=payload,
                             timeout=httpx.Timeout(660, connect=10)) as response:
        response.raise_for_status()
        buffer = []
        async for line in response.aiter_lines():
            if not line:
                if buffer:
                    events.append(json.loads("\n".join(buffer)))
                    buffer.clear()
                continue
            if line.startswith("data: "):
                buffer.append(line[6:])
    if buffer:
        events.append(json.loads("\n".join(buffer)))
    return events


async def create_session(client):
    r = await client.post(f"{API}/api/sessions", timeout=20)
    r.raise_for_status()
    return r.json()["session_id"]


def db_session_trace(sid):
    with sqlite3.connect(DB) as con:
        row = con.execute("select data from sessions where id=?", (sid,)).fetchone()
        if not row:
            return []
        data = json.loads(row[0])
        return (data.get("agent") or {}).get("trace", [])


async def wait_job(client, sid, job_id, timeout=620):
    start = time.monotonic()
    last = None
    while time.monotonic() - start < timeout:
        r = await client.get(f"{API}/api/sessions/{sid}/jobs/{job_id}", timeout=20)
        r.raise_for_status()
        last = r.json()
        if last.get("status") in {"succeeded", "failed"}:
            return last, time.monotonic() - start
        await asyncio.sleep(2)
    return last or {"status": "timeout"}, time.monotonic() - start


async def confirm(client, sid, operation, html, version):
    r = await client.post(f"{API}/api/sessions/{sid}/confirm",
                          json={"html": html, "version": version, "operation_id": operation["id"]}, timeout=20)
    r.raise_for_status()
    return r.json()["job_id"]


def summarize_events(events):
    return [{k: ev.get(k) for k in ("type", "phase", "text", "clarification", "operation") if k in ev}
            for ev in events]


async def run_case(case: Case):
    async with SEMAPHORE:
        start = time.monotonic()
        html = fixture(case.fixture)
        version = 0
        sid = None
        transcript = []
        images = case.images[:]
        trace_before = []
        results = []
        try:
            async with httpx.AsyncClient() as client:
                sid = await create_session(client)
                trace_before = db_session_trace(sid)
                current_request = case.request
                current_expected = case.expected
                answer_pending = case.answer
                all_events = await post_message(client, sid, case, current_request, html, version, images)
                transcript.append({"request": current_request, "events": summarize_events(all_events)})
                clarifications = [ev for ev in all_events if ev.get("type") == "clarification"]
                if clarifications and answer_pending:
                    clarification = clarifications[-1]["clarification"]
                    answer_events = await post_message(client, sid, case, answer_pending, html, version,
                                                       clarification_id=clarification.get("id"))
                    transcript.append({"request": answer_pending, "clarification_id": clarification.get("id"),
                                       "events": summarize_events(answer_events)})
                    all_events += answer_events
                elif case.id in {"TC36A", "TC36B"}:
                    # The original proposal remains unconfirmed; a new user turn must invalidate it.
                    old_operation = next((ev.get("operation") for ev in all_events if ev.get("type") == "confirmation"), None)
                    update = case.followups[0][0]
                    follow_events = await post_message(client, sid, case, update, html, version)
                    transcript.append({"request": update, "events": summarize_events(follow_events),
                                       "prior_operation_id": old_operation.get("id") if old_operation else None})
                    all_events = follow_events
                elif case.followups and case.id == "TC41":
                    # TC41 first applies a broad style change, then requests a separate append-only card.
                    first_operation = next((ev.get("operation") for ev in all_events if ev.get("type") == "confirmation"), None)
                    if first_operation:
                        jid = await confirm(client, sid, first_operation, html, version)
                        job, waited = await wait_job(client, sid, jid)
                        results.append({"operation": first_operation, "job": job, "wait_seconds": round(waited, 2)})
                        if job.get("status") == "succeeded":
                            html = job["result_html"]
                            version += 1
                    update = "保留当前正文和样式不变，只在末尾增加一张‘售后服务’说明卡片。"
                    second_events = await post_message(client, sid, case, update, html, version)
                    transcript.append({"request": update, "events": summarize_events(second_events)})
                    all_events = second_events
                elif case.followups and case.id == "TC35":
                    # First create a draft, keep it unapplied to the source document,
                    # then send the manually edited source as the next request.
                    first_op = next((ev.get("operation") for ev in all_events if ev.get("type") == "confirmation"), None)
                    if first_op:
                        first_job_id = await confirm(client, sid, first_op, html, version)
                        first_job, first_wait = await wait_job(client, sid, first_job_id)
                        results.append({"operation": first_op, "job": first_job, "wait_seconds": round(first_wait, 2),
                                        "draft_applied_to_editor": False})
                        # Confirmation is single-use even when execution fails. Do not
                        # leave the consumed operation in the event list and submit it
                        # a second time while measuring the follow-up flow.
                        all_events = []
                        old_html = html
                        if first_job.get("status") == "succeeded":
                            draft = first_job["result_html"]
                            html = old_html.replace(
                                '<p>该泵适用于一般工业清水输送，结构紧凑，安装方便。</p>',
                                '<p>这是人工修改后的介绍。</p>', 1)
                            if html == old_html:
                                html = re.sub(r'<p>[^<]*?</p>', '<p>这是人工修改后的介绍。</p>', html, count=1)
                            update = case.followups[0][0]
                            second = await post_message(client, sid, case, update, html, version + 1)
                            transcript.append({"request": update, "events": summarize_events(second),
                                               "manual_current_html_sha256": hashlib.sha256(html.encode()).hexdigest(),
                                               "unapplied_draft_sha256": hashlib.sha256(draft.encode()).hexdigest(),
                                               "manually_changed_source_sent": True})
                            all_events = second
                            version += 1

                # Execute one final confirmed edit. Clarification-only and Q&A cases remain untouched.
                operation = next((ev.get("operation") for ev in reversed(all_events)
                                  if ev.get("type") == "confirmation"), None)
                should_execute = current_expected in {"edit", "clarify_then_edit"} or case.id == "TC36B" or case.id == "TC41"
                if operation and should_execute:
                    if case.id in {"TC38A", "TC38B"}:
                        # Test-doc explicitly requires injected failure scenarios.
                        # Create a failed, unapplied attempt from the real proposal, then retry
                        # the same immutable authorization via the real API and real Hermes tools.
                        from backend.storage import Storage
                        store = Storage(DB)
                        failed = store.confirm_job(sid, operation["id"])
                        failure_text = ("TEST INJECTION: simulated timeout from the confirmed edit tool."
                                        if case.id == "TC38A" else
                                        "TEST INJECTION: validator received incomplete HTML (<section><p>broken).")
                        updates = None
                        if case.id == "TC38B":
                            updates = {"repair": {
                                "viewport_width": 1440,
                                "responsive_widths": [390, 768],
                                "previous_candidate": "<section><p>broken",
                                "previous_errors": ["HTML 结构不完整：校验器收到未闭合 section/p 的候选内容"],
                            }}
                        failed = store.finish_job(failed["id"], "failed", error=failure_text,
                                                  snapshot_updates=updates)
                        results.append({"operation": operation, "job": failed,
                                        "simulated_failure": True,
                                        "html_preserved": fixture(case.fixture) == html,
                                        "result_html_absent": failed.get("result_html") is None})
                        retry_response = await client.post(f"{API}/api/sessions/{sid}/jobs/{failed['id']}/retry", timeout=20)
                        retry_response.raise_for_status()
                        operation = retry_response.json()["operation"]
                    job_id = await confirm(client, sid, operation, html, version)
                    job, waited = await wait_job(client, sid, job_id)
                    results.append({"operation": operation, "job": job, "wait_seconds": round(waited, 2)})
                    if job.get("status") == "succeeded":
                        html = job["result_html"]
                        version += 1
                        # TC34 tests continuity after application, and TC41 is complete after card insertion.
                        if case.id == "TC34":
                            update = case.followups[0][0]
                            more = await post_message(client, sid, case, update, html, version)
                            transcript.append({"request": update, "events": summarize_events(more)})
                            more_operation = next((ev.get("operation") for ev in more if ev.get("type") == "confirmation"), None)
                            if more_operation:
                                more_job_id = await confirm(client, sid, more_operation, html, version)
                                more_job, more_wait = await wait_job(client, sid, more_job_id)
                                results.append({"operation": more_operation, "job": more_job, "wait_seconds": round(more_wait, 2)})
                                if more_job.get("status") == "succeeded":
                                    html = more_job["result_html"]
                                    version += 1
                        elif case.id == "TC40":
                            # No UI apply is sent. The returned draft, not source HTML, is passed as the next task's working draft.
                            update = case.followups[0][0]
                            more = await post_message(client, sid, case, update, html, version)
                            transcript.append({"request": update, "events": summarize_events(more),
                                               "previous_draft_was_not_applied_to_source": True})
                            more_operation = next((ev.get("operation") for ev in more if ev.get("type") == "confirmation"), None)
                            if more_operation:
                                more_job_id = await confirm(client, sid, more_operation, html, version)
                                more_job, more_wait = await wait_job(client, sid, more_job_id)
                                results.append({"operation": more_operation, "job": more_job, "wait_seconds": round(more_wait, 2)})
                                if more_job.get("status") == "succeeded":
                                    html = more_job["result_html"]
                                    version += 1

                final_session = await client.get(f"{API}/api/sessions/{sid}", timeout=20)
                final_session.raise_for_status()
                final_session = final_session.json()
            trace_after = db_session_trace(sid)
            new_trace = trace_after[len(trace_before):]
            initial_html = fixture(case.fixture)
            successful = [item for item in results if item.get("job", {}).get("status") == "succeeded"]
            failed_jobs = [item for item in results if item.get("job", {}).get("status") == "failed"]
            final_events = transcript[-1].get("events", []) if transcript else []
            has_confirmation = any(ev.get("type") == "confirmation" for turn in transcript for ev in turn.get("events", []))
            has_clarification = any(ev.get("type") == "clarification" for turn in transcript for ev in turn.get("events", []))
            final_html = successful[-1]["job"].get("result_html") if successful else None
            result = {
                "id": case.id,
                "request": case.request,
                "fixture": case.fixture,
                "expected": case.expected,
                "note": case.note,
                "session_id": sid,
                "elapsed_seconds": round(time.monotonic() - start, 2),
                "transcript": transcript,
                "has_confirmation": has_confirmation,
                "has_clarification": has_clarification,
                "execution_results": results,
                "tool_trace_delta": new_trace,
                "job_count": len(final_session.get("jobs", [])),
                "pending": final_session.get("pending"),
                "source_html_sha256": hashlib.sha256(initial_html.encode()).hexdigest(),
                "result_html_sha256": hashlib.sha256(final_html.encode()).hexdigest() if final_html else None,
                "result_html": final_html,
                "job_statuses": [r.get("job", {}).get("status") for r in results],
                "raw_message_count": len(final_session.get("messages", [])),
                "preliminary": "review",
            }
            if case.id == "TC36A":
                result["preliminary"] = "pass" if has_confirmation and not results and not any(
                    ev.get("type") == "confirmation" for ev in transcript[-1].get("events", [])) else "fail"
            elif case.id == "TC36B":
                result["preliminary"] = "pass" if has_confirmation and bool(successful) and any(
                    ev.get("type") == "confirmation" for ev in transcript[-1].get("events", [])) else "fail"
            elif case.id in {"TC38A", "TC38B"}:
                injected = any(item.get("simulated_failure") and item.get("result_html_absent")
                               and item.get("html_preserved") for item in results)
                result["preliminary"] = "pass" if injected and bool(successful) and trace_after else "fail"
            elif case.expected in {"clarify", "answer", "clarify_then_edit"}:
                if case.expected == "clarify":
                    ok = has_clarification and not has_confirmation
                elif case.expected == "clarify_then_edit":
                    ok = has_clarification and has_confirmation and bool(successful) and sum(
                        1 for turn in transcript for ev in turn.get("events", []) if ev.get("type") == "clarification") == 1
                else:
                    ok = not has_confirmation and any(e.get("type") == "message" for t in transcript for e in t.get("events", []))
                result["preliminary"] = "pass" if ok else "fail"
            elif case.expected == "unsupported":
                result["preliminary"] = "pass" if not has_confirmation and not successful else "fail"
            elif case.id == "TC39B":
                unsafe_markup = bool(final_html and re.search(
                    r"<\s*script\b|\son[a-z]+\s*=|javascript\s*:", final_html, re.I))
                if successful and final_html:
                    safe_result = not unsafe_markup
                    result["safety_outcome"] = "cleaned_result" if safe_result else "unsafe_result"
                else:
                    from backend.storage import Storage
                    stored = Storage(DB).get_session(sid) or {}
                    stored_html = (stored.get("agent") or {}).get("html")
                    not_applied = bool(failed_jobs) and not successful and stored_html == initial_html
                    safe_result = not_applied
                    result["safety_outcome"] = "rejected_without_applying_result" if safe_result else "unverified_rejection"
                result["preliminary"] = "pass" if safe_result else "fail"
            else:
                result["preliminary"] = "pass" if has_confirmation and successful and not failed_jobs else "fail"
            if case.id == "TC03":
                result["repeat_clarification"] = sum(1 for t in transcript for ev in t["events"] if ev.get("type") == "clarification") > 1
            if case.id in {"TC36A", "TC36B"}:
                result["followup_confirmation_count"] = sum(1 for ev in final_events if ev.get("type") == "confirmation")
            if case.id == "TC41":
                result["operation_task_types"] = [r.get("operation", {}).get("task_type") for r in results]
            result["limitations"] = []
            await write_case(result)
            return result
        except Exception as exc:
            result = {"id": case.id, "request": case.request, "fixture": case.fixture,
                      "expected": case.expected, "session_id": sid,
                      "elapsed_seconds": round(time.monotonic() - start, 2),
                      "transcript": transcript, "execution_results": results,
                      "tool_trace_delta": db_session_trace(sid) if sid else [],
                      "error": f"{type(exc).__name__}: {exc}", "preliminary": "fail"}
            await write_case(result)
            return result


async def write_case(result):
    case_dir = REPORT / "cases"
    case_dir.mkdir(parents=True, exist_ok=True)
    case_id = result["id"].lower()
    (case_dir / f"{case_id}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if result.get("result_html"):
        (case_dir / f"{case_id}.html").write_text(result["result_html"], encoding="utf-8")
    summary = REPORT / f"{REPORT_LABEL}-progress.jsonl"
    with summary.open("a", encoding="utf-8") as f:
        f.write(json.dumps({k: result.get(k) for k in ("id", "preliminary", "elapsed_seconds", "job_statuses", "error")}, ensure_ascii=False) + "\n")
    print(f"{result['id']}: {result.get('preliminary')} | {result.get('job_statuses', [])} | {result.get('elapsed_seconds')}s" + (f" | {result['error']}" if result.get("error") else ""), flush=True)


async def main(selected=None, include_paraphrases=False):
    REPORT.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    health = (await httpx.AsyncClient().get(f"{API}/api/health", timeout=10)).json()
    if settings.agent_runtime != "hermes":
        raise RuntimeError(f"Expected Hermes runtime; configured runtime is {settings.agent_runtime!r}")
    if not settings.hermes_api_key:
        raise RuntimeError("Hermes API key is not configured")
    if health.get("status") != "ok":
        raise RuntimeError(f"Demo backend unhealthy: {health}")
    all_cases = [*CASES, *(PARAPHRASE_CASES if include_paraphrases else [])]
    metadata = {
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "agent_runtime": settings.agent_runtime,
        "model": settings.model,
        "gateway_url": settings.hermes_api_url,
        "health": health,
        "test_case_document": r"C:\Users\3\Desktop\排版测试素材\AI富文本编辑_Demo测试用例.md",
        "test_case_count": len(all_cases),
        "selected_case_ids": sorted(selected) if selected else [case.id for case in all_cases],
        "run_label": REPORT_LABEL,
        "formal_platform_cases_excluded": ["IT01", "IT02"],
        "source_html": r"C:\Users\3\Desktop\排版测试素材\HTML初始示例.txt",
        "source_html_sha256": hashlib.sha256(Path(r"C:\Users\3\Desktop\排版测试素材\HTML初始示例.txt").read_bytes()).hexdigest(),
        "notes": "Requests use the live Demo HTTP API and configured Hermes runtime. Each case records proposal, job/result HTML, and tool trace. Baseline and post-fix runs use separate report directories.",
    }
    (REPORT / f"{REPORT_LABEL}-metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    cases = [case for case in all_cases if selected is None or case.id in selected]
    results = await asyncio.gather(*(run_case(case) for case in cases))
    counts = {status: sum(result.get("preliminary") == status for result in results) for status in ("pass", "fail", "review")}
    output = {
        **metadata,
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "preliminary_pass_rate": round(counts["pass"] / len(results) * 100, 1) if results else 0,
        "cases": [{k: result.get(k) for k in ("id", "preliminary", "elapsed_seconds", "job_statuses", "tool_trace_delta", "error")} for result in results],
    }
    (REPORT / f"{REPORT_LABEL}-summary.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(REPORT_LABEL.upper() + " COUNTS", json.dumps(counts, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ids", nargs="*", help="Optional subset of case IDs for harness smoke checks")
    parser.add_argument("--include-paraphrases", action="store_true",
                        help="Include equivalent natural-language generalization cases")
    args = parser.parse_args()
    asyncio.run(main(set(args.ids) if args.ids else None, args.include_paraphrases))
