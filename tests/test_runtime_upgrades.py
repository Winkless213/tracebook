import json
import sys
from contextlib import contextmanager
from types import ModuleType

import pytest
from fastapi.testclient import TestClient
from test_answers import FakeModel
from test_knowledge import bundle
from test_support import LOG, RAW, SYMPTOM, FakeSupportModel

from devrag.app import create_app
from devrag.demo import TrustedRateLimiter, extract_client_ip
from devrag.support.checkpointer import open_checkpointer


def _parse_sse(raw_text: str) -> list[dict]:
    frames = []
    for block in raw_text.strip().split('\n\n'):
        if not block.strip():
            continue
        frame = {'id': None, 'event': 'message', 'data': None}
        for line in block.splitlines():
            if line.startswith('id: '):
                frame['id'] = int(line[4:])
            elif line.startswith('event: '):
                frame['event'] = line[7:]
            elif line.startswith('data: '):
                frame['data'] = json.loads(line[6:])
        frames.append(frame)
    return frames


def test_checkpoint_history_and_time_travel_fork_preserve_parent_and_redact(tmp_path, monkeypatch):
    monkeypatch.setenv('APP_PASSWORD', 'local-test-password-only')
    monkeypatch.setenv('SESSION_SECRET', 'local-test-session-secret-at-least-32-characters')
    app = create_app(tmp_path, FakeModel(), start_worker=False, support_model=FakeSupportModel())
    with TestClient(app) as browser:
        browser.headers['X-Requested-With'] = 'Tracebook'
        assert browser.post('/api/login', json={'password': 'local-test-password-only'}).status_code == 200

        created = browser.post('/api/support/sessions', json={'symptom': SYMPTOM}).json()
        parent_id = created['thread_id']
        supplemented = browser.post(
            f'/api/support/sessions/{parent_id}/supplement',
            json={'product_version': 'v4.1.0', 'reproduction': '升级后重启即复现', 'log_text': LOG},
        )
        assert supplemented.status_code == 200
        assert supplemented.json()['status'] == 'awaiting_confirmation'

        history_resp = browser.get(f'/api/support/sessions/{parent_id}/checkpoints')
        assert history_resp.status_code == 200
        history = history_resp.json()
        assert history['backend'] == 'sqlite'
        assert len(history['checkpoints']) >= 2
        assert all(item['forkable'] for item in history['checkpoints'])

        early_cp = history['checkpoints'][0]['checkpoint_id']
        forked_resp = browser.post(
            f'/api/support/sessions/{parent_id}/fork',
            json={
                'checkpoint_id': early_cp,
                'product_version': 'v4.2.0-hotfix',
                'reproduction': '调整连接池至 32 后复测',
                'log_text': f'2026-12-07T06:00:00Z ERROR retry token={RAW[2]}\n',
            },
        )
        assert forked_resp.status_code == 201
        child = forked_resp.json()
        assert child['thread_id'] != parent_id
        assert child['parent_thread_id'] == parent_id
        assert child['parent_checkpoint_id'] == early_cp
        assert child['product_version'] == 'v4.2.0-hotfix'
        assert child['status'] == 'awaiting_confirmation'
        assert RAW[2] not in forked_resp.text
        assert any(ev['kind'] == 'forked' for ev in child['events'])

        # 父会话仍保持原版本，不被子分叉覆盖
        parent_after = browser.get(f'/api/support/sessions/{parent_id}').json()
        assert parent_after['product_version'] == 'v4.1.0'

        # 不属于该会话的 checkpoint_id 必须返回 404
        missing_fork = browser.post(
            f'/api/support/sessions/{parent_id}/fork',
            json={'checkpoint_id': 'nonexistent-checkpoint-id'},
        )
        assert missing_fork.status_code == 404


def test_zero_knowledge_hit_on_bound_project_leaves_explicit_observability_warning(tmp_path, monkeypatch):
    """AG-6 边界验收：关联项目但检索命中 0 条知识片段时，事件流与报告警告必须留下显式记录。"""
    monkeypatch.setenv('APP_PASSWORD', 'local-test-password-only')
    monkeypatch.setenv('SESSION_SECRET', 'local-test-session-secret-at-least-32-characters')
    app = create_app(tmp_path, FakeModel(), start_worker=False, support_model=FakeSupportModel())
    with TestClient(app) as browser:
        browser.headers['X-Requested-With'] = 'Tracebook'
        browser.post('/api/login', json={'password': 'local-test-password-only'})
        data = bundle({'docs/unrelated.md': '# 静态配色\n按钮圆角使用 8px。'}).model_dump(by_alias=True)
        pid = browser.post('/api/import', json=data).json()['project']['id']

        thread = browser.post('/api/support/sessions', json={'symptom': 'PostgreSQL 死锁导致事务回滚异常', 'project_id': pid}).json()['thread_id']
        resumed = browser.post(
            f'/api/support/sessions/{thread}/supplement',
            json={'product_version': 'v1.0', 'reproduction': '并发提交死锁'},
        ).json()
        assert any('命中 0 条片段' in limit for limit in resumed['report']['verification']['limitations'])
        assert any('知识片段 0 条' in ev['message'] for ev in resumed['events'])


def test_sse_streams_support_last_event_id_resume(tmp_path, monkeypatch):
    monkeypatch.setenv('APP_PASSWORD', 'local-test-password-only')
    monkeypatch.setenv('SESSION_SECRET', 'local-test-session-secret-at-least-32-characters')
    app = create_app(tmp_path, FakeModel(), start_worker=False, support_model=FakeSupportModel())
    with TestClient(app) as browser:
        browser.headers['X-Requested-With'] = 'Tracebook'
        browser.post('/api/login', json={'password': 'local-test-password-only'})

        # 1) Support session SSE + Last-Event-ID 续传
        created = browser.post('/api/support/sessions', json={'symptom': SYMPTOM}).json()
        tid = created['thread_id']
        first_frames = _parse_sse(browser.get(f'/api/support/sessions/{tid}/stream').text)
        step_ids = [f['id'] for f in first_frames if f['event'] == 'step']
        assert len(step_ids) >= 2
        cutoff = step_ids[-1]

        browser.post(
            f'/api/support/sessions/{tid}/supplement',
            json={'product_version': 'v4.1.0', 'reproduction': '升级后重启即复现', 'log_text': 'ERROR timeout\n'},
        )
        resumed_frames = _parse_sse(
            browser.get(f'/api/support/sessions/{tid}/stream', headers={'Last-Event-ID': str(cutoff)}).text
        )
        resumed_step_ids = [f['id'] for f in resumed_frames if f['event'] == 'step']
        assert resumed_step_ids and all(eid > cutoff for eid in resumed_step_ids)
        assert resumed_frames[-1]['event'] == 'end'
        assert resumed_frames[-1]['data']['status'] == 'awaiting_confirmation'

        # 2) Question SSE + Last-Event-ID 续传
        data = bundle({'README.md': '任务恢复计数器上限为一次。'}).model_dump(by_alias=True)
        pid = browser.post('/api/import', json=data).json()['project']['id']
        q = browser.post('/api/questions', json={'project_id': pid, 'question': '任务恢复计数上限是多少？'}, headers={'Idempotency-Key': 'sse-question-01'}).json()
        app.state.worker.process_next()
        q_frames = _parse_sse(browser.get(f"/api/questions/{q['id']}/stream").text)
        q_steps = [f['id'] for f in q_frames if f['event'] == 'step']
        assert len(q_steps) >= 2
        partial = _parse_sse(browser.get(f"/api/questions/{q['id']}/stream", headers={'Last-Event-ID': str(q_steps[0])}).text)
        assert all(f['id'] > q_steps[0] for f in partial if f['event'] == 'step')
        assert partial[-1]['event'] == 'end'


def test_demo_sandbox_is_physically_isolated_from_private_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv('APP_PASSWORD', 'local-test-password-only')
    monkeypatch.setenv('SESSION_SECRET', 'local-test-session-secret-at-least-32-characters')
    app = create_app(tmp_path, FakeModel(), start_worker=False, support_model=FakeSupportModel())

    with TestClient(app) as owner:
        visitor = TestClient(app, raise_server_exceptions=True)
        owner.headers['X-Requested-With'] = 'Tracebook'
        visitor.headers['X-Requested-With'] = 'Tracebook'

        # 拥有者在私人空间导入私密仓库并建私密客服工单
        assert owner.post('/api/login', json={'password': 'local-test-password-only'}).status_code == 200
        private_bundle = bundle({'src/secret_logic.py': '# 内部专属算法\ndef calc(): return 42'}, project='private-erp').model_dump(by_alias=True)
        private_pid = owner.post('/api/import', json=private_bundle).json()['project']['id']
        private_tid = owner.post('/api/support/sessions', json={'symptom': '私人生产库内部对账差异工单'}).json()['thread_id']

        # 访客进入公开演示沙盒
        enter = visitor.post('/api/demo/enter')
        assert enter.status_code == 200
        assert visitor.get('/api/session').json() == {'authenticated': True, 'demo': True}

        # 访客只能看到沙盒预置公开项目，绝不可见私人项目与私人工单
        demo_projects = visitor.get('/api/projects').json()
        assert [p['name'] for p in demo_projects] == ['tracebook']
        assert all(p['id'] != private_pid for p in demo_projects)
        assert visitor.get(f'/api/projects/{private_pid}/snapshots').status_code == 404
        assert visitor.get(f'/api/support/sessions/{private_tid}').status_code == 404

        # 访客在沙盒禁止执行快照导入与历史会话同步
        assert visitor.post('/api/import', json=private_bundle).status_code == 403
        assert visitor.post('/api/history/projects', json={'name': 'hack'}).status_code == 403

        # 访客可在沙盒内完整体验预置问答、断点续跑与检查点分叉
        demo_sessions = visitor.get('/api/support/sessions').json()
        assert len(demo_sessions) >= 2
        confirm_ticket = next(s for s in demo_sessions if s['status'] == 'awaiting_confirmation')
        cps = visitor.get(f"/api/support/sessions/{confirm_ticket['thread_id']}/checkpoints").json()['checkpoints']
        forked = visitor.post(
            f"/api/support/sessions/{confirm_ticket['thread_id']}/fork",
            json={'checkpoint_id': cps[0]['checkpoint_id'], 'product_version': 'v1.5.0-sandbox', 'reproduction': '沙盒分叉验证'},
        )
        assert forked.status_code == 201
        assert forked.json()['status'] == 'awaiting_confirmation'

        # 私人空间同样完全不受沙盒写入污染
        owner_sessions = owner.get('/api/support/sessions').json()
        assert [s['thread_id'] for s in owner_sessions] == [private_tid]


def test_trusted_peer_ip_extraction_blocks_forged_cdn_headers():
    class FakeClient:
        def __init__(self, host):
            self.host = host

    class FakeReq:
        def __init__(self, peer, headers):
            self.client = FakeClient(peer)
            self.headers = {k.lower(): v for k, v in headers.items()}

    # 外部直连源站伪造 CF-Connecting-IP 必须被忽略，回退为真实直接对端 IP
    forged = FakeReq('198.51.100.77', {'CF-Connecting-IP': '203.0.113.1', 'X-Forwarded-For': '203.0.113.2'})
    assert extract_client_ip(forged) == '198.51.100.77'

    # 本机回环反代（如 cloudflared / Caddy）才采纳 CF-Connecting-IP
    loopback = FakeReq('127.0.0.1', {'CF-Connecting-IP': '203.0.113.9'})
    assert extract_client_ip(loopback) == '203.0.113.9'

    limiter = TrustedRateLimiter(limit=2, window_seconds=60.0)
    assert limiter.allow(FakeReq('198.51.100.77', {'CF-Connecting-IP': '1.1.1.1'})) is True
    assert limiter.allow(FakeReq('198.51.100.77', {'CF-Connecting-IP': '2.2.2.2'})) is True
    # 第三次即使继续轮换伪造 CF-Connecting-IP 也必须命中限流
    assert limiter.allow(FakeReq('198.51.100.77', {'CF-Connecting-IP': '3.3.3.3'})) is False


def test_postgres_checkpointer_adapter_validation_and_lifecycle(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match='postgresql://'):
        open_checkpointer(tmp_path, postgres_url='mysql://localhost/db')

    events = []

    class FakePostgresSaver:
        def setup(self):
            events.append('setup')

    @contextmanager
    def fake_from_conn_string(url):
        events.append(('enter', url))
        try:
            yield FakePostgresSaver()
        finally:
            events.append('exit')

    fake_pkg = ModuleType('langgraph.checkpoint.postgres')
    fake_pkg.PostgresSaver = type('PostgresSaver', (), {'from_conn_string': staticmethod(fake_from_conn_string)})
    monkeypatch.setitem(sys.modules, 'langgraph.checkpoint.postgres', fake_pkg)

    managed = open_checkpointer(tmp_path, postgres_url='postgresql://tracebook:secret@localhost:5432/tracebook')
    assert managed.backend == 'postgres'
    managed.close()
    assert events == [('enter', 'postgresql://tracebook:secret@localhost:5432/tracebook'), 'setup', 'exit']


def test_one_step_session_start_runs_full_analysis_and_redacts_log(tmp_path, monkeypatch):
    monkeypatch.setenv('APP_PASSWORD', 'local-test-password-only')
    monkeypatch.setenv('SESSION_SECRET', 'local-test-session-secret-at-least-32-characters')
    app = create_app(tmp_path, FakeModel(), start_worker=False, support_model=FakeSupportModel())
    with TestClient(app) as browser:
        browser.headers['X-Requested-With'] = 'Tracebook'
        assert browser.post('/api/login', json={'password': 'local-test-password-only'}).status_code == 200

        resp = browser.post(
            '/api/support/sessions',
            json={
                'symptom': SYMPTOM,
                'product_version': 'v4.2.0',
                'reproduction': '升级反代后首次请求即触发',
                'log_text': LOG,
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data['status'] == 'awaiting_confirmation'
        assert data['report'] is not None
        for secret in RAW:
            assert secret not in resp.text
