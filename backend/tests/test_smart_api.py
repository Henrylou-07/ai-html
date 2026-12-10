import json
import time

from fastapi.testclient import TestClient

from backend import main
from backend.service import DemoService
from backend.storage import Storage
from backend.tests.test_validation import SOURCE
from backend.tests.test_workflow import ScriptedModel, proposal


def setup_client(monkeypatch, tmp_path, generator):
    monkeypatch.setattr(main, 'RUNTIME', tmp_path)
    monkeypatch.setattr(main, 'storage', Storage(tmp_path / 'state.sqlite'))
    monkeypatch.setattr(main, 'service', DemoService(model=ScriptedModel(responses=[proposal()]), generator=generator))
    main.locks.clear()
    return TestClient(main.app)


def confirmation(response):
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    return next(event['operation'] for event in events if event['type'] == 'confirmation')


def wait_job(client, sid, job_id):
    for _ in range(300):
        job = client.get(f'/api/sessions/{sid}/jobs/{job_id}').json()
        if job['status'] != 'running':
            return job
        time.sleep(.02)
    raise AssertionError('background job did not finish')


def test_background_job_persists_result_and_duplicate_confirmation_is_rejected(monkeypatch, tmp_path):
    calls = []
    async def generator(source, args, repair):
        calls.append(source)
        return source.replace('color:black', 'color:blue')
    with setup_client(monkeypatch, tmp_path, generator) as client:
        sid = client.post('/api/sessions').json()['session_id']
        op = confirmation(client.post(f'/api/sessions/{sid}/messages', json={'message': '标题改蓝', 'html': SOURCE, 'version': 3}))
        assert calls == []
        payload = {'operation_id': op['id'], 'html': SOURCE, 'version': 3}
        job_id = client.post(f'/api/sessions/{sid}/confirm', json=payload).json()['job_id']
        assert client.post(f'/api/sessions/{sid}/confirm', json=payload).status_code == 409
        job = wait_job(client, sid, job_id)
        assert job['status'] == 'succeeded'
        assert 'color:blue' in job['result_html']
        restored = client.get(f'/api/sessions/{sid}').json()
        assert any(message.get('job_id') == job_id for message in restored['messages'])
        assert restored['jobs'][0]['result_html'] == job['result_html']
        assert calls == [SOURCE]


def test_retry_uses_failed_original_snapshot_after_document_changes(monkeypatch, tmp_path):
    calls = []
    async def generator(source, args, repair):
        calls.append(source)
        if len(calls) == 1:
            raise RuntimeError('injected failure')
        return source.replace('color:black', 'color:blue')
    with setup_client(monkeypatch, tmp_path, generator) as client:
        sid = client.post('/api/sessions').json()['session_id']
        op = confirmation(client.post(f'/api/sessions/{sid}/messages', json={'message': '标题改蓝', 'html': SOURCE, 'version': 1}))
        first = client.post(f'/api/sessions/{sid}/confirm', json={'operation_id': op['id'], 'html': SOURCE, 'version': 1}).json()['job_id']
        assert wait_job(client, sid, first)['status'] == 'failed'
        retry = client.post(f'/api/sessions/{sid}/jobs/{first}/retry').json()['operation']
        second = client.post(f'/api/sessions/{sid}/confirm', json={'operation_id': retry['id'], 'html': SOURCE + 'changed', 'version': 2}).json()['job_id']
        job = wait_job(client, sid, second)
        assert job['status'] == 'succeeded'
        assert job['snapshot']['source'] == SOURCE
        assert job['snapshot']['task_context']['original_request'] == '标题改蓝'
        assert (job['snapshot']['task_context']['confirmed_operation']['requirements']
                == job['snapshot']['args']['requirements'])
        assert calls == [SOURCE, SOURCE]


def test_pending_confirmation_and_agent_checkpoint_survive_restart(monkeypatch, tmp_path):
    async def generator(source, args, repair):
        return source.replace('color:black', 'color:blue')
    with setup_client(monkeypatch, tmp_path, generator) as client:
        sid = client.post('/api/sessions').json()['session_id']
        op = confirmation(client.post(f'/api/sessions/{sid}/messages', json={'message': '标题改蓝', 'html': SOURCE, 'version': 1}))
    main.locks.clear()
    monkeypatch.setattr(main, 'service', DemoService(model=ScriptedModel(responses=[proposal()]), generator=generator))
    with TestClient(main.app) as client:
        assert client.get(f'/api/sessions/{sid}').json()['pending']['id'] == op['id']
        job_id = client.post(f'/api/sessions/{sid}/confirm', json={'operation_id': op['id'], 'html': SOURCE, 'version': 1}).json()['job_id']
        assert wait_job(client, sid, job_id)['status'] == 'succeeded'


def test_program_style_choice_survives_task_snapshot(monkeypatch, tmp_path):
    from langchain_core.messages import AIMessage
    from backend.generator import QwenGenerator
    class NeverModel:
        async def ainvoke(self, *args, **kwargs):
            raise AssertionError('不得调用 HTML 模型')
    model_proposal = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'modify', 'requirements': '标题改蓝色', 'target_selector': '#title',
        'style_changes': {'color': 'blue'}}, 'id': 'style', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"modify","style_only":true,"style_changes":{"color":"blue"}}')])
    monkeypatch.setattr(main, 'RUNTIME', tmp_path)
    monkeypatch.setattr(main, 'storage', Storage(tmp_path / 'state.sqlite'))
    monkeypatch.setattr(main, 'service', DemoService(model=ScriptedModel(responses=[model_proposal]),
        intent_model=router, generator=QwenGenerator(NeverModel())))
    main.locks.clear()
    with TestClient(main.app) as client:
        sid = client.post('/api/sessions').json()['session_id']
        op = confirmation(client.post(f'/api/sessions/{sid}/messages', json={'message': '标题改蓝色', 'html': SOURCE, 'version': 2}))
        assert op['style_only'] is True
        assert '_task_context' not in op
        job_id = client.post(f'/api/sessions/{sid}/confirm', json={'operation_id': op['id'], 'html': SOURCE, 'version': 2}).json()['job_id']
        job = wait_job(client, sid, job_id)
        assert job['status'] == 'succeeded'
        assert job['snapshot']['args']['style_only'] is True
        assert job['snapshot']['task_context']['original_request'] == '标题改蓝色'
        assert job['snapshot']['task_context']['confirmed_operation']['requirements'] == '标题改蓝色'


def test_user_product_facts_survive_confirmation_snapshot_without_demo_profile(monkeypatch, tmp_path):
    from langchain_core.messages import AIMessage
    proposal_message = AIMessage(content='', tool_calls=[{'name': 'generate_html', 'args': {
        'task_type': 'describe', 'requirements': 'Generate the supplied product details',
    }, 'id': 'laser-description', 'type': 'tool_call'}])
    router = ScriptedModel(responses=[AIMessage(content='{"decision":"execute","task_type":"describe"}')])
    captured = []

    async def generator(source, args, repair):
        captured.append(args['product_info'])
        return '<html><body><h1>FL-3000 Industrial Fiber Laser Cutter</h1><p>3000 W; 1500 mm cutting width.</p></body></html>'

    monkeypatch.setattr(main, 'RUNTIME', tmp_path)
    monkeypatch.setattr(main, 'storage', Storage(tmp_path / 'state.sqlite'))
    monkeypatch.setattr(main, 'service', DemoService(model=ScriptedModel(responses=[proposal_message]), intent_model=router, generator=generator))
    main.locks.clear()
    with TestClient(main.app) as client:
        sid = client.post('/api/sessions').json()['session_id']
        request = '为工业光纤激光切割机生成详情，型号：FL-3000；功率：3000 W；切割幅面：1500 mm。'
        response = client.post(f'/api/sessions/{sid}/messages', json={'message': request, 'html': '', 'version': 0})
        op = confirmation(response)
        assert '_product_info' not in op
        job_id = client.post(f'/api/sessions/{sid}/confirm', json={
            'operation_id': op['id'], 'html': '', 'version': 0,
        }).json()['job_id']
        job = wait_job(client, sid, job_id)
        assert job['status'] == 'succeeded', job.get('error')
        assert job['snapshot']['product_info'] == {}
        assert captured == [{}]
        assert 'CP-750' not in job['result_html']
