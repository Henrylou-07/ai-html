import importlib.util
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest


def storage_type():
    assert importlib.util.find_spec('backend.storage') is not None
    from backend.storage import Storage
    return Storage


def set_job_owner(path, job_id, pid):
    with sqlite3.connect(path) as db:
        db.execute('UPDATE jobs SET owner_pid = ? WHERE id = ?', (pid, job_id))


def test_session_and_results_survive_reopening(tmp_path):
    Store = storage_type()
    path = tmp_path / 'state.sqlite3'
    store = Store(path)
    pending = {'id': 'approval-1', 'summary': '生成描述'}
    store.create_session('s1', {'history': [{'role': 'user', 'content': '写描述'}], 'pending': pending})
    snapshot = {'html': '<p>old</p>', 'version': 3, 'task_type': 'description'}
    job = store.confirm_job('s1', 'approval-1', snapshot)
    store.finish_job(job['id'], 'succeeded', result_html='<html><body>new</body></html>')

    reopened = Store(path)
    assert reopened.get_session('s1')['history'][0]['content'] == '写描述'
    assert reopened.get_session('s1')['pending'] is None
    assert reopened.get_job(job['id'])['snapshot'] == snapshot
    assert reopened.list_jobs('s1')[0]['result_html'] == '<html><body>new</body></html>'


def test_confirmation_is_single_use_even_with_simultaneous_requests(tmp_path):
    Store = storage_type()
    store = Store(tmp_path / 'state.sqlite3')
    store.create_session('s1', {'pending': {'id': 'approval-1'}})
    outcomes = []
    barrier = threading.Barrier(2)

    def confirm():
        barrier.wait()
        try:
            outcomes.append(store.confirm_job('s1', 'approval-1', {'html': 'old'}))
        except ValueError:
            outcomes.append(None)

    threads = [threading.Thread(target=confirm) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(outcome is not None for outcome in outcomes) == 1
    assert len(store.list_jobs('s1')) == 1


def test_retry_keeps_failed_job_original_snapshot_and_needs_new_confirmation(tmp_path):
    Store = storage_type()
    store = Store(tmp_path / 'state.sqlite3')
    store.create_session('s1', {'pending': {'id': 'first', 'summary': '扩写'}})
    snapshot = {'html': '<p>original</p>', 'version': 5, 'args': {'task_type': 'description', 'requirements': '扩写'}}
    failed = store.confirm_job('s1', 'first', snapshot)
    store.finish_job(failed['id'], 'failed', error='network')
    pending = store.retry_job(failed['id'], 'second')
    assert pending['snapshot'] == snapshot
    assert store.get_session('s1')['pending']['id'] == 'second'
    with pytest.raises(ValueError):
        store.confirm_job('s1', 'second', {'html': '<p>later edit</p>'})
    retried = store.confirm_job('s1', 'second')
    assert retried['snapshot'] == snapshot
    assert retried['id'] != failed['id']


def test_failed_repair_candidate_is_saved_for_confirmed_retry_without_replacing_source(tmp_path):
    store = storage_type()(tmp_path / 'state.sqlite3')
    store.create_session('s1', {'pending': {'id': 'first'}})
    original = {'source': '<html><body><p>Original copy</p></body></html>', 'version': 2,
                'args': {'task_type': 'relayout', 'requirements': '重新排版'}}
    failed = store.confirm_job('s1', 'first', original)
    repair = {'previous_candidate': '<html><body><p>Broken draft</p></body></html>',
              'previous_errors': ['table overflow']}
    store.finish_job(failed['id'], 'failed', error='layout validation failed',
                     snapshot_updates={'repair': repair})

    pending = store.retry_job(failed['id'], 'second')
    retried = store.confirm_job('s1', 'second')

    assert pending['snapshot']['source'] == original['source']
    assert retried['snapshot']['source'] == original['source']
    assert retried['snapshot']['repair'] == repair


def test_retry_can_upgrade_legacy_table_job_to_programmatic_column_edit(tmp_path):
    store = storage_type()(tmp_path / 'state.sqlite3')
    requirements = '将技术参数表格改为3列布局，保留原参数行内容'
    operation = {'id': 'first', 'task_type': 'modify', 'requirements': requirements,
                 'target_selector': 'table', 'summary': '调整参数表格'}
    store.create_session('s1', {'pending': operation})
    snapshot = {'source': '<html><body><table><tr><th>Parameter</th><th>Specification</th></tr>'
                         '<tr><td>Power</td><td>750 W</td></tr></table></body></html>',
                'version': 3, 'args': {'task_type': 'modify', 'requirements': requirements}}
    failed = store.confirm_job('s1', 'first', snapshot)
    store.finish_job(failed['id'], 'failed', error='model changed table data')
    retried = store.retry_job(failed['id'], 'second',
                              {'table_columns': 3},
                              {'args': {**snapshot['args'], 'table_columns': 3}})
    assert retried['table_columns'] == 3
    assert retried['snapshot']['args']['table_columns'] == 3
    retried_job = store.confirm_job('s1', 'second')
    assert retried_job['snapshot']['args']['table_columns'] == 3


def test_recovery_marks_only_interrupted_running_jobs_failed(tmp_path):
    Store = storage_type()
    path = tmp_path / 'state.sqlite3'
    store = Store(path)
    store.create_session('s1', {'pending': {'id': 'a'}})
    running = store.confirm_job('s1', 'a', {'html': 'one'})
    set_job_owner(path, running['id'], -1)
    state = store.get_session('s1')
    state['pending'] = {'id': 'b'}
    store.save_session('s1', state)
    finished = store.confirm_job('s1', 'b', {'html': 'two'})
    store.finish_job(finished['id'], 'succeeded', result_html='<html><body>ok</body></html>')
    assert store.recover_interrupted_jobs() == 1
    assert store.get_job(running['id'])['status'] == 'failed'
    assert store.get_job(finished['id'])['status'] == 'succeeded'


def test_recovery_keeps_jobs_owned_by_a_live_process(tmp_path):
    Store = storage_type()
    path = tmp_path / 'state.sqlite3'
    store = Store(path)
    store.create_session('s1', {'pending': {'id': 'a'}, 'agent': {
        'thread_id': 'active-thread', 'fresh': False, 'pending': None,
        'history': [{'role': 'user', 'content': '改写这一段'}]}})
    job = store.confirm_job('s1', 'a', {'html': '<p>source</p>'})

    # A second app lifespan in the same live process must not treat this job as
    # abandoned. This mirrors TestClient starting while the demo server is busy.
    reopened = Store(path)
    assert reopened.recover_interrupted_jobs() == 0
    assert reopened.get_job(job['id'])['status'] == 'running'
    agent = reopened.get_session('s1')['agent']
    assert agent['thread_id'] == 'active-thread'
    assert agent['fresh'] is False


def test_recovery_resets_interrupted_agent_checkpoint_without_losing_history(tmp_path):
    path = tmp_path / 'state.sqlite3'
    store = storage_type()(path)
    store.create_session('s1', {'pending': {'id': 'a'}, 'agent': {
        'thread_id': 'old-thread', 'fresh': False, 'pending': None, 'history': [{'role': 'user', 'content': '标题改蓝'}]}})
    job = store.confirm_job('s1', 'a', {'source': '<p>old</p>'})
    set_job_owner(path, job['id'], -1)
    store.recover_interrupted_jobs()
    restored = store.get_session('s1')['agent']
    assert restored['thread_id'] != 'old-thread'
    assert restored['fresh'] is True
    assert restored['history'][0]['content'] == '标题改蓝'


def test_recovery_only_interrupts_stale_legacy_jobs_without_owner(tmp_path):
    Store = storage_type()
    path = tmp_path / 'state.sqlite3'
    store = Store(path)
    store.create_session('recent', {'pending': {'id': 'recent'}})
    recent = store.confirm_job('recent', 'recent', {'html': 'recent'})
    store.create_session('stale', {'pending': {'id': 'stale'}})
    stale = store.confirm_job('stale', 'stale', {'html': 'stale'})
    with sqlite3.connect(path) as db:
        db.execute('UPDATE jobs SET owner_pid = NULL WHERE id IN (?, ?)',
                   (recent['id'], stale['id']))
        old_time = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        db.execute('UPDATE jobs SET updated_at = ? WHERE id = ?', (old_time, stale['id']))

    assert store.recover_interrupted_jobs() == 1
    assert store.get_job(recent['id'])['status'] == 'running'
    assert store.get_job(stale['id'])['status'] == 'failed'


def test_running_job_progress_survives_reopening(tmp_path):
    store = storage_type()(tmp_path / 'state.sqlite3')
    store.create_session('s1', {'pending': {'id': 'a'}})
    job = store.confirm_job('s1', 'a', {'source': '<p>old</p>'})
    store.update_progress(job['id'], '正在核对产品资料…')
    assert storage_type()(tmp_path / 'state.sqlite3').get_job(job['id'])['status_text'] == '正在核对产品资料…'
