import asyncio
import base64
import hmac
import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .service import DemoService, Session, RunContext, GenerateArgs, digest
from .storage import Storage
from .product_info import PRODUCT_INFO
from .hermes_edit_runtime import HermesEditRuntime
from .module_ranges import unwrap_operation_range_marker
from .task_context import record_confirmation


service = DemoService()
RUNTIME = Path(__file__).resolve().parents[1] / '.runtime'
UPLOAD_DIR = RUNTIME / 'uploads'
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
storage = Storage(RUNTIME / 'smart-edit.sqlite')
locks = {}
background_tasks = set()
hermes_edit_runtime = HermesEditRuntime()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    storage.recover_interrupted_jobs()
    async with AsyncSqliteSaver.from_conn_string(str(RUNTIME / 'checkpoints.sqlite')) as saver:
        service.checkpointer = saver
        if service.agent is not None:
            service._build_agent()
        yield


app = FastAPI(title='Ueeshop AI Smart Edit Demo', lifespan=lifespan)


def session_lock(sid):
    return locks.setdefault(sid, asyncio.Lock())


def dump_session(session):
    return {name: getattr(session, name) for name in (
        'html', 'version', 'thread_id', 'history', 'pending', 'fresh',
        'trace', 'completed', 'viewport_width', 'responsive_widths', 'recent_uploads',
        'pending_clarification', 'clarification_used', 'failed_task_context', 'task_context')}


async def analyze_uploaded_images(uploaded_images, image_attachments, describe_images):
    """Attach per-file vision status without dropping an uploaded asset on failure."""
    if not uploaded_images:
        return []
    analysis_failed = False
    try:
        notes = await describe_images([image.model_dump() for image in image_attachments])
    except Exception:
        logger.exception('Uploaded image analysis failed; retaining assets for Agent decision.')
        notes = []
        analysis_failed = True
    if isinstance(notes, str):
        notes = [notes] if len(uploaded_images) == 1 else []
    if not isinstance(notes, list):
        notes = []
    for index, image in enumerate(uploaded_images):
        note = notes[index] if index < len(notes) and isinstance(notes[index], str) else ''
        image['visual_notes'] = note.strip()[:1200]
        image['visual_analysis_status'] = (
            'available' if image['visual_notes'] and not analysis_failed else 'failed')
        image['upload_order'] = index + 1
    return uploaded_images


def failed_job_context(job, error):
    snapshot = job.get('snapshot') or {}
    args = snapshot.get('args') or {}
    operation = job.get('operation') or {}
    return {
        'request': str(args.get('requirements') or operation.get('requirements') or '')[:4000],
        'task_type': args.get('task_type') or operation.get('task_type'),
        'image_intent': args.get('image_intent') or operation.get('image_intent', 'none'),
        'reference_image_urls': list(args.get('reference_image_urls')
                                     or operation.get('reference_image_urls') or []),
        'execution_plan': str(args.get('execution_plan') or operation.get('execution_plan')
                              or operation.get('summary') or '')[:1000],
        'summary': str(operation.get('summary') or '')[:1000],
        'error': str(error or '生成失败，请重试。')[:1500],
        'uploaded_images': list(snapshot.get('uploaded_images')
                                or operation.get('uploaded_images') or []),
        'user_context': list(snapshot.get('user_context') or [])[-8:],
        'task_context': snapshot.get('task_context') or operation.get('_task_context') or {},
    }


def stored_session(sid):
    data = storage.get_session(sid)
    if data is None:
        raise HTTPException(404, '会话已失效，请重新建立会话。')
    if sid not in service.sessions:
        service.sessions[sid] = Session(**data.get('agent', {}))
    return data


def public_operation(op):
    return {key: value for key, value in op.items()
            if key not in {'hash', 'snapshot', '_product_info', '_product_fields', '_task_context'}} if op else None


class DocumentRequest(BaseModel):
    html: str = Field(max_length=500_000)
    version: int = Field(ge=0)


class ProductFormFields(BaseModel):
    product_name: str = Field(default='', max_length=255)
    product_code: str = Field(default='', max_length=255)
    short_description: str = Field(default='', max_length=500)
    core_information: str = Field(default='', max_length=12000)


class MessageRequest(DocumentRequest):
    viewport_width: int = Field(default=1920, ge=240, le=2400)
    responsive_widths: list[int] = Field(default_factory=lambda: [390], max_length=4)
    message: str = Field(min_length=1, max_length=4000)
    clarification_id: str | None = Field(default=None, max_length=100)
    images: list['ImageAttachment'] = Field(default_factory=list)
    product_fields: ProductFormFields = Field(default_factory=ProductFormFields)

    @model_validator(mode='after')
    def validate_total_image_payload(self):
        if sum(len(image.data_url) for image in self.images) > 35_000_000:
            raise ValueError('本轮图片总大小不能超过 25 MB。')
        return self


class ImageAttachment(BaseModel):
    name: str = Field(min_length=1, max_length=240)
    data_url: str = Field(min_length=30, max_length=7_000_000)

    @field_validator('data_url')
    @classmethod
    def validate_image_data_url(cls, value):
        match = re.fullmatch(r'data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/]+={0,2})', value)
        if not match:
            raise ValueError('只支持 PNG、JPG 或 WebP 图片。')
        try:
            raw = base64.b64decode(match.group(2), validate=True)
        except ValueError as exc:
            raise ValueError('图片数据格式无效。') from exc
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError('单张图片不能超过 5 MB。')
        return value


def persist_image_attachment(image, upload_dir=UPLOAD_DIR):
    match = re.fullmatch(r'data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/]+={0,2})', image.data_url)
    if not match:
        raise ValueError('只支持 PNG、JPG 或 WebP 图片。')
    extension = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}[match.group(1)]
    filename = f'{uuid4().hex}.{extension}'
    Path(upload_dir).mkdir(parents=True, exist_ok=True)
    (Path(upload_dir) / filename).write_bytes(base64.b64decode(match.group(2), validate=True))
    return {'name': image.name, 'url': f'/uploads/{filename}'}


class ConfirmRequest(DocumentRequest):
    operation_id: str


class HermesEditToolRequest(BaseModel):
    tool: str
    job_id: str = Field(min_length=1, max_length=100)
    current_html: str | None = Field(default=None, max_length=500_000)


async def encode_events(events):
    # Keep-alive packets keep proxies from treating long model invocations as idle.
    iterator = events.__aiter__()
    task = asyncio.create_task(anext(iterator, None))
    try:
        while True:
            done, _ = await asyncio.wait([task], timeout=15)
            if not done:
                yield ': keep-alive\n\n'
                continue
            event = task.result()
            if event is None:
                break
            yield 'data: ' + json.dumps(event, ensure_ascii=False) + '\n\n'
            task = asyncio.create_task(anext(iterator, None))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await iterator.aclose()


def stream(events):
    return StreamingResponse(encode_events(events), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.post('/internal/hermes-edit-tool')
async def execute_hermes_edit_tool(payload: HermesEditToolRequest,
                                   x_hermes_tool_key: str = Header(default='')):
    expected_key = service.settings.hermes_api_key
    if not expected_key or not hmac.compare_digest(x_hermes_tool_key, expected_key):
        raise HTTPException(401, 'Hermes 编辑工具未通过本机授权。')
    try:
        return await hermes_edit_runtime.dispatch(payload.job_id, payload.tool, payload.current_html)
    except ValueError as exc:
        return {'status': 'error', 'html': payload.current_html or '', 'error': str(exc), 'trace': []}


@app.get('/api/health')
def health():
    return {'status': 'ok', 'configured': bool(service.settings.api_key), 'model': service.settings.model}


@app.post('/api/sessions')
def create_session():
    sid = service.create_session()
    storage.create_session(sid, {'agent': dump_session(service.sessions[sid]), 'messages': [], 'pending': None})
    return {'session_id': sid}


@app.get('/api/product-info')
def product_info():
    return PRODUCT_INFO


@app.get('/api/sessions/{sid}')
def get_session(sid: str):
    data = stored_session(sid)
    return {'session_id': sid, 'messages': data.get('messages', []),
            'pending': public_operation(data.get('pending')), 'jobs': storage.list_jobs(sid)}


@app.post('/api/sessions/{sid}/messages')
async def message(sid: str, payload: MessageRequest):
    async def events():
        async with session_lock(sid):
            try:
                data = stored_session(sid)
            except HTTPException:
                yield {'type': 'error', 'text': '会话已失效，请刷新页面重新建立会话。'}
                return
            if payload.clarification_id:
                pending = service.sessions[sid].pending_clarification
                if not pending or pending.get('id') != payload.clarification_id:
                    yield {'type': 'error', 'text': '澄清问题已失效，请重新描述需求。'}
                    return
                record = next((item for item in reversed(data.get('messages', []))
                               if item.get('clarification', {}).get('id') == payload.clarification_id), None)
                if record is None:
                    yield {'type': 'error', 'text': '找不到对应的澄清记录，请重新描述需求。'}
                    return
                record['clarification']['answered'] = True
                record['clarification']['answer'] = payload.message
            else:
                data['messages'].append({'id': str(uuid4()), 'role': 'user', 'text': payload.message})
            data['pending'] = None
            storage.save_session(sid, data)
            try:
                agent_message = payload.message
                uploaded_images = []
                if payload.images:
                    uploaded_images = [persist_image_attachment(image) for image in payload.images]
                    yield {'type': 'status', 'phase': 'recognizing', 'text': '正在识别上传图片…'}
                    uploaded_images = await analyze_uploaded_images(
                        uploaded_images, payload.images, service.describe_images)
                    # Keep attachment metadata separate from the user's request.
                    # The Agent and generator receive these assets as structured context.
                async for event in service.message(sid, agent_message, payload.html, payload.version,
                                                  payload.viewport_width, uploaded_images, payload.responsive_widths,
                                                  product_fields=payload.product_fields.model_dump(),
                                                  clarification_id=payload.clarification_id):
                    if event['type'] in {'message', 'confirmation'}:
                        text = event.get('text') if event['type'] == 'message' else event['operation']['summary']
                        data['messages'].append({'id': str(uuid4()), 'role': 'assistant', 'text': text})
                    if event['type'] == 'clarification':
                        data['messages'].append({'id': event['clarification']['id'], 'role': 'assistant',
                                                 'clarification': event['clarification']})
                    if event['type'] == 'confirmation':
                        operation = service.sessions[sid].pending
                        args = GenerateArgs.model_validate(operation).model_dump()
                        data['pending'] = {**operation, 'snapshot': {'source': payload.html, 'version': payload.version,
                            'viewport_width': payload.viewport_width, 'responsive_widths': payload.responsive_widths,
                            'args': args, 'product_info': operation.get('_product_info', {}),
                            'product_fields': operation.get('_product_fields', {}),
                            'task_context': operation.get('_task_context', {}),
                            'uploaded_images': operation.get('uploaded_images', []),
                            'user_context': [item['content'] for item in service.sessions[sid].history if item.get('role') == 'user'][-6:]}}
                    if event['type'] == 'error':
                        data['messages'].append({'id': str(uuid4()), 'role': 'assistant', 'text': event['text'], 'error': True})
                    data['agent'] = dump_session(service.sessions[sid])
                    storage.save_session(sid, data)
                    yield event
            finally:
                data['agent'] = dump_session(service.sessions[sid])
                storage.save_session(sid, data)
    return stream(events())


@app.post('/api/sessions/{sid}/confirm')
async def confirm(sid: str, payload: ConfirmRequest):
    async with session_lock(sid):
        data = stored_session(sid)
        operation = data.get('pending')
        if not operation or operation['id'] != payload.operation_id:
            raise HTTPException(409, '确认已失效或操作已执行。')
        if not operation.get('retry_of') and (operation['base_version'] != payload.version or operation['hash'] != digest(payload.html)):
            raise HTTPException(409, '内容已变更，此次确认已失效，请基于最新内容重新提出需求。')
        saved_snapshot = operation.get('snapshot')
        if isinstance(saved_snapshot, dict) and operation.get('_task_context'):
            saved_snapshot['task_context'] = record_confirmation(
                operation['_task_context'], saved_snapshot.get('args') or operation)
            operation['snapshot'] = saved_snapshot
            data['pending'] = operation
            storage.save_session(sid, data)
        try:
            job = storage.confirm_job(sid, payload.operation_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        data = storage.get_session(sid)
        data['messages'].append({'id': str(uuid4()), 'role': 'user', 'text': '开始生成'})
        data['messages'].append({'id': str(uuid4()), 'role': 'assistant', 'text': '', 'job_id': job['id']})
        data['agent'] = dump_session(service.sessions[sid])
        data['agent']['pending'] = None
        storage.save_session(sid, data)
        task = asyncio.create_task(run_job(sid, job))
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)
        return {'job_id': job['id']}


async def run_job(sid, job):
    async with session_lock(sid):
        snapshot = job['snapshot']
        is_retry_job = bool(job['operation'].get('retry_of'))
        retry_trace_recorded = False
        try:
            if is_retry_job:
                service._ensure_agent()
                ctx = RunContext(source=snapshot['source'], emit=lambda event: storage.update_progress(job['id'], event.get('text', '')) if event.get('type') == 'status' else None,
                    authorized=snapshot['args'], viewport_width=snapshot['viewport_width'],
                    responsive_widths=snapshot.get('responsive_widths', [390]),
                    product_info=snapshot['product_info'], user_context=snapshot.get('user_context', []),
                    product_fields=snapshot.get('product_fields', {}),
                    task_context=record_confirmation(
                        snapshot.get('task_context') or job['operation'].get('_task_context') or {},
                        snapshot['args']),
                    uploaded_images=snapshot.get('uploaded_images', []), trace=['generate_html'],
                    initial_repair=snapshot.get('repair'))
                if service.settings.agent_runtime == 'hermes':
                    await service.execute_hermes_task(
                        ctx, snapshot['args'], job['id'], hermes_edit_runtime,
                        initial_html=snapshot['source'],
                        initial_errors=(snapshot.get('repair') or {}).get('previous_errors'),
                    )
                else:
                    await service.execute(ctx, snapshot['args'])
                if not ctx.candidate:
                    raise ValueError(ctx.failure or '未获得有效 HTML。')
                result = unwrap_operation_range_marker(ctx.candidate, snapshot['args'])
                session = service.sessions[sid]
                session.trace.extend(ctx.trace)
                retry_trace_recorded = True
                session.completed.append({'version': snapshot['version'] + 1, **snapshot['args']})
                session.history.append({'role': 'assistant', 'content': '上次确认的任务已重新生成并保存。'})
                service._reset_thread(session)
            else:
                result = None
                error = None
                async def execute_confirmed_tools(ctx, args, repair_errors=None):
                    return await service.execute_hermes_task(
                        ctx, args, job['id'], hermes_edit_runtime,
                        initial_html=ctx.candidate if repair_errors else None,
                        initial_errors=repair_errors,
                    )
                async for event in service.confirm(sid, job['operation']['id'], snapshot['source'],
                                                   snapshot['version'], snapshot['product_info'], snapshot.get('user_context', []),
                                                   snapshot.get('responsive_widths', [390]),
                                                   snapshot.get('product_fields', {}),
                                                   hermes_executor=execute_confirmed_tools,
                                                   task_context=snapshot.get('task_context') or
                                                   job['operation'].get('_task_context') or {}):
                    if event['type'] == 'applied':
                        result = event['html']
                    elif event['type'] == 'error':
                        error = event['text']
                    elif event['type'] == 'status':
                        storage.update_progress(job['id'], event['text'])
                if result is None:
                    raise ValueError(error or '未获得有效 HTML。')
            storage.finish_job(job['id'], 'succeeded', result_html=result)
            session = service.sessions.get(sid)
            if session:
                session.failed_task_context = None
        except Exception as exc:
            session = service.sessions.get(sid)
            if is_retry_job and session and 'ctx' in locals() and not retry_trace_recorded:
                session.trace.extend(ctx.trace)
                retry_trace_recorded = True
            repair = session.failed_repair if session else None
            if job['operation'].get('retry_of') and 'ctx' in locals():
                repair = ctx.last_repair
            storage.finish_job(job['id'], 'failed', error=str(exc) or '生成失败，请重试。',
                               snapshot_updates={'repair': repair} if repair else None)
            if session:
                session.failed_repair = None
                session.failed_task_context = failed_job_context(job, exc)
        data = storage.get_session(sid)
        if data is not None:
            data['agent'] = dump_session(service.sessions[sid])
            storage.save_session(sid, data)


@app.get('/api/sessions/{sid}/jobs/{job_id}')
def get_job(sid: str, job_id: str):
    job = storage.get_job(job_id)
    if not job or job['session_id'] != sid:
        raise HTTPException(404, '任务不存在。')
    return job


@app.post('/api/sessions/{sid}/jobs/{job_id}/retry')
async def retry(sid: str, job_id: str):
    async with session_lock(sid):
        stored_session(sid)
        job = storage.get_job(job_id)
        if not job or job['session_id'] != sid:
            raise HTTPException(404, '任务不存在。')
        try:
            # A retry reuses the confirmed operation and immutable snapshot.
            # Never infer a new structural table edit from free-form text here.
            operation = storage.retry_job(job_id, str(uuid4()))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {'operation': public_operation(operation)}


DIST = Path(__file__).resolve().parents[1] / 'dist'
app.mount('/uploads', StaticFiles(directory=UPLOAD_DIR), name='uploads')
if DIST.exists():
    app.mount('/assets', StaticFiles(directory=DIST / 'assets'), name='assets')

    @app.get('/')
    def index():
        return FileResponse(DIST / 'index.html')

    @app.get('/product-pump.svg')
    def product_image():
        return FileResponse(DIST / 'product-pump.svg', media_type='image/svg+xml')
