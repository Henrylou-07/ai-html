from fastapi.testclient import TestClient

from backend import main
from backend.config import Settings
from backend.service import DemoService
from backend.tests.test_validation import SOURCE


def test_missing_key_reports_configuration_without_fake_generation(monkeypatch):
    monkeypatch.setattr(main, 'service', DemoService(settings=Settings(api_key='')))
    client = TestClient(main.app)
    assert client.get('/api/health').json()['configured'] is False
    sid = client.post('/api/sessions').json()['session_id']
    response = client.post(f'/api/sessions/{sid}/messages', json={'message': '重新排版', 'html': SOURCE, 'version': 0})
    assert response.status_code == 200
    assert 'text/event-stream' in response.headers['content-type']
    assert 'DASHSCOPE_API_KEY' in response.text
    assert '"type": "applied"' not in response.text


def test_api_rejects_invalid_payloads_and_expired_sessions():
    client = TestClient(main.app)
    assert client.post('/api/sessions/unknown/messages', json={'message': '', 'html': '', 'version': -1}).status_code == 422
    response = client.post('/api/sessions/unknown/confirm', json={'operation_id': 'old', 'html': SOURCE, 'version': 0})
    assert '会话已失效' in response.text


def test_uploaded_image_is_persisted_and_served_from_backend():
    import base64
    from pathlib import Path
    from backend.main import ImageAttachment, UPLOAD_DIR, persist_image_attachment

    # A tiny valid PNG. The static route serves the exact bytes the editor later references.
    data = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/lZ8AAAAASUVORK5CYII=')
    payload = ImageAttachment(name='new product.png', data_url='data:image/png;base64,' + base64.b64encode(data).decode())
    asset = persist_image_attachment(payload)
    path = UPLOAD_DIR / Path(asset['url']).name
    try:
        response = TestClient(main.app).get(asset['url'])
        assert response.status_code == 200
        assert response.content == data
        assert asset['url'].startswith('/uploads/')
    finally:
        path.unlink(missing_ok=True)


def test_failed_image_task_context_survives_session_persistence(tmp_path):
    from backend.main import dump_session, failed_job_context
    from backend.service import Session
    from backend.storage import Storage

    uploaded = {'name': 'reference.png', 'url': '/uploads/' + 'a' * 32 + '.png',
                'visual_notes': '三列卡片', 'visual_analysis_status': 'available'}
    job = {
        'operation': {'task_type': 'relayout', 'image_intent': 'reference',
                      'execution_plan': '参考图片重排模块', 'summary': '参考图片重排模块'},
        'snapshot': {'args': {'task_type': 'relayout', 'image_intent': 'reference',
                              'requirements': '参考图重排模块', 'execution_plan': '参考图片重排模块'},
                     'uploaded_images': [uploaded], 'user_context': ['参考图重排模块']},
    }
    failed = failed_job_context(job, '校验失败')
    session = Session(failed_task_context=failed)
    store = Storage(tmp_path / 'sessions.sqlite')
    store.create_session('s1', {'agent': dump_session(session)})

    restored = store.get_session('s1')['agent']

    assert restored['failed_task_context']['uploaded_images'] == [uploaded]
    assert restored['failed_task_context']['request'] == '参考图重排模块'
    assert 'source' not in restored['failed_task_context']
