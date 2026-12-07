from contextlib import contextmanager
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from filelock import FileLock, Timeout
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from .. import tracing
from ..store import now
from .chat import SupportChat
from .checkpointer import open_checkpointer
from .model import SupportModel
from .redact import mask_data, mask_text
from .report import build_report, collect_evidence, render_report
from .schemas import SessionConfirm, SessionFork, SessionStart, SessionSupplement
from .store import SupportStore

LOG_GUIDANCE = ('请提供软件版本、运行环境和可重复操作；日志请粘贴故障前后片段（最多 64000 UTF-8 字节），'
                '保留时间、错误码和调用栈，先去除密码、令牌及私人资料。没有日志可先提供版本与复现步骤；'
                '本接口不读取本机路径、不解压文件。')


class SupportState(TypedDict):
    thread_id: str
    project_id: str | None
    symptom: str
    product_version: str
    reproduction: str
    masked_log: str
    redaction_notes: list[str]
    evidence: list[dict]
    warnings: list[str]
    report: dict | None
    status: str
    error: str | None
    case_id: str | None


def missing_fields(state):
    return [key for key in ('product_version', 'reproduction') if not state.get(key)]


def merge_supplement(state, supplied):
    fields = {key: value for key, value in supplied.items() if key in ('product_version', 'reproduction', 'masked_log') and value}
    return {**fields, 'redaction_notes': sorted(set(state['redaction_notes'] + supplied.get('redaction_notes', []))),
            'report': None, 'error': None, 'case_id': None, 'status': 'processing'}


class SupportService:
    def __init__(self, root, model=None, retriever=None, search=None, *, postgres_url=None):
        self.root = Path(root) / 'support'
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'locks').mkdir(exist_ok=True)
        self.store = SupportStore(self.root / 'support.sqlite')
        self.model, self.retriever = model or SupportModel(), retriever
        self.chat = SupportChat(self.root, self.store, self.model, self.retriever, search)
        self._checkpointer = open_checkpointer(self.root, postgres_url=postgres_url)
        self.checkpoint_backend = self._checkpointer.backend
        graph = StateGraph(SupportState)
        for name, node in (('collect', self._collect), ('retrieve', self._retrieve), ('analyze', self._analyze),
                           ('feedback', self._feedback), ('save_case', self._save_case)):
            graph.add_node(name, node)
        graph.add_edge(START, 'collect')
        graph.add_conditional_edges('collect', lambda state: 'collect' if missing_fields(state) else 'retrieve')
        graph.add_edge('retrieve', 'analyze')
        graph.add_conditional_edges('analyze', lambda state: 'feedback' if state['report'] else END)
        graph.add_conditional_edges('feedback', lambda state: 'collect' if state['status'] == 'processing'
                                    else 'save_case' if state['status'] == 'resolved' else END)
        graph.add_edge('save_case', END)
        self.graph = graph.compile(checkpointer=self._checkpointer.saver)

    def close(self):
        self._checkpointer.close()

    @staticmethod
    def _config(thread_id, checkpoint_id=None):
        configurable = {'thread_id': thread_id}
        if checkpoint_id:
            configurable['checkpoint_id'] = checkpoint_id
        return {'configurable': configurable}

    @contextmanager
    def _lock(self, thread_id):
        self.store.session(thread_id)
        lock = FileLock(self.root / 'locks' / (thread_id + '.lock'))
        try:
            lock.acquire(timeout=0)
        except Timeout:
            raise ValueError('此会话正在处理，请稍后重试') from None
        try:
            yield
        finally:
            lock.release()

    def _invoke(self, thread_id, payload):
        # 关掉 LangSmith 自动追踪，会话状态不整段进入观测平台；可选的 Langfuse（tracing.py）只记录脱敏后的材料和结果。
        with tracing_context(enabled=False):
            self.graph.invoke(payload, self._config(thread_id))
        view = self.view(thread_id)
        self.store.mark(thread_id, view['status'], view['pending'], view['error'])
        if view['case_id']:
            self.store.attach_case(thread_id, view['case_id'])
        checkpoint_id = view.get('latest_checkpoint_id') or ''
        if view['status'] == 'awaiting_info':
            missing = '、'.join(view['pending'].get('missing', [])) if view.get('pending') else ''
            self.store.event(thread_id, 'interrupt', f'挂起等待补充材料（缺项：{missing}）', node='collect', checkpoint_id=checkpoint_id)
        elif view['status'] == 'awaiting_confirmation':
            self.store.event(thread_id, 'interrupt', '分析完成，挂起等待人工核验确认', node='feedback', checkpoint_id=checkpoint_id)
        elif view['status'] == 'resolved':
            self.store.event(thread_id, 'resolved', '已确认解决并归档案例', node='save_case', checkpoint_id=checkpoint_id)
        elif view['status'] == 'unresolved':
            self.store.event(thread_id, 'unresolved', '标记为未解决，等待新线索', node='feedback', checkpoint_id=checkpoint_id)
        return self.view(thread_id)

    def start(self, symptom, project_id=None, product_version=None, reproduction=None, log_text=None):
        request = SessionStart(
            symptom=symptom,
            project_id=project_id,
            product_version=product_version,
            reproduction=reproduction,
            log_text=log_text,
        )
        if request.project_id and self.retriever:
            self.retriever.store.resolve(request.project_id)
        text, notes = mask_text(request.symptom)
        extra_raw = {
            key: value
            for key, value in {
                'product_version': request.product_version,
                'reproduction': request.reproduction,
                'masked_log': request.log_text,
            }.items()
            if value
        }
        safe_extra, extra_notes = mask_data(extra_raw) if extra_raw else ({}, [])
        merged_notes = sorted(set(notes + extra_notes))
        thread_id = str(uuid4())
        self.store.create_session(thread_id, request.project_id, text)
        self.store.event(thread_id, 'created', '会话已创建', node='start')
        state = {
            'thread_id': thread_id,
            'project_id': request.project_id,
            'symptom': text,
            'product_version': safe_extra.get('product_version', ''),
            'reproduction': safe_extra.get('reproduction', ''),
            'masked_log': safe_extra.get('masked_log', ''),
            'redaction_notes': merged_notes,
            'evidence': [],
            'warnings': [],
            'report': None,
            'status': 'processing',
            'error': None,
            'case_id': None,
        }
        with self._lock(thread_id):
            return self._invoke(thread_id, state)

    def supplement(self, thread_id, payload):
        request = SessionSupplement.model_validate(payload)
        safe, notes = mask_data(request.model_dump(exclude_none=True))
        if 'log_text' in safe:
            safe['masked_log'] = safe.pop('log_text')
        safe['redaction_notes'] = notes
        with self._lock(thread_id):
            view = self.view(thread_id)
            if view['status'] in ('awaiting_info', 'awaiting_confirmation'):
                self.store.event(thread_id, 'resumed', '已注入补充材料，从断点恢复执行', node='collect',
                                 checkpoint_id=view.get('latest_checkpoint_id') or '')
                return self._invoke(thread_id, Command(resume={'action': 'supplement', **safe}))
            if view['status'] in ('unresolved', 'failed'):
                self.store.event(thread_id, 'resumed', '补充材料后重新进入分析链路', node='collect',
                                 checkpoint_id=view.get('latest_checkpoint_id') or '')
                return self._invoke(thread_id, merge_supplement(view, safe))
            raise ValueError('当前会话不能补充资料')

    def confirm(self, thread_id, resolved, resolution_note=''):
        request = SessionConfirm(resolved=resolved, resolution_note=resolution_note)
        safe, _ = mask_data(request.model_dump())
        with self._lock(thread_id):
            view = self.view(thread_id)
            if view['status'] == 'resolved' and request.resolved:
                return view
            if view['status'] != 'awaiting_confirmation':
                raise ValueError('只有已生成报告、等待确认的会话可以确认')
            return self._invoke(thread_id, Command(resume={'action': 'confirm', **safe}))

    def retry(self, thread_id):
        with self._lock(thread_id):
            view = self.view(thread_id)
            if view['status'] == 'failed':
                self.store.event(thread_id, 'retry', '从最近检查点重试分析', node='analyze',
                                 checkpoint_id=view.get('latest_checkpoint_id') or '')
                return self._invoke(thread_id, {'status': 'processing', 'error': None, 'report': None})
            if view['status'] == 'processing':
                return self._invoke(thread_id, None)
            raise ValueError('当前会话无需重试，请补充信息或确认报告')

    def events_since(self, thread_id, after_id=0):
        row = self.store.session(thread_id)
        return row['status'], self.store.events(thread_id, after_id)

    def checkpoints(self, thread_id):
        row = self.store.session(thread_id)
        history = list(self.graph.get_state_history(self._config(thread_id)))
        items = []
        for snapshot in reversed(history):
            metadata = dict(snapshot.metadata or {})
            step = metadata.get('step', -1)
            if step < 0 and not snapshot.values:
                continue
            values = dict(snapshot.values or {})
            checkpoint_id = snapshot.config.get('configurable', {}).get('checkpoint_id', '')
            parent_id = (snapshot.parent_config or {}).get('configurable', {}).get('checkpoint_id')
            pending = next((item.value for task in snapshot.tasks for item in task.interrupts), None)
            evidence = values.get('evidence') or []
            knowledge_hits = sum(1 for item in evidence if item.get('kind') == 'knowledge')
            node = snapshot.next[0] if snapshot.next else ('save_case' if values.get('case_id') else 'end')
            status = ('awaiting_info' if pending['kind'] == 'need_info' else 'awaiting_confirmation') if pending else (
                'processing' if snapshot.next else values.get('status', 'processing'))
            items.append({
                'checkpoint_id': checkpoint_id,
                'parent_checkpoint_id': parent_id,
                'step': step,
                'source': metadata.get('source', 'loop'),
                'node': node,
                'next': list(snapshot.next),
                'status': status,
                'interrupt_kind': pending.get('kind') if isinstance(pending, dict) else None,
                'product_version': values.get('product_version', ''),
                'has_reproduction': bool(values.get('reproduction')),
                'has_log': bool(values.get('masked_log')),
                'evidence_count': len(evidence),
                'knowledge_hits': knowledge_hits,
                'has_report': bool(values.get('report')),
                'created_at': getattr(snapshot, 'created_at', None),
                'forkable': bool(values.get('symptom') or row.get('symptom')),
            })
        return {'thread_id': thread_id, 'backend': self.checkpoint_backend, 'checkpoints': items}

    def fork(self, thread_id, payload):
        request = SessionFork.model_validate(payload)
        with self._lock(thread_id):
            row = self.store.session(thread_id)
            history = list(self.graph.get_state_history(self._config(thread_id)))
            target = next(
                (snap for snap in history if snap.config.get('configurable', {}).get('checkpoint_id') == request.checkpoint_id),
                None,
            )
            if target is None:
                raise KeyError(request.checkpoint_id)
            base = dict(target.values or {})
        raw_overrides = {
            key: value
            for key, value in request.model_dump(exclude_none=True).items()
            if key in ('product_version', 'reproduction', 'log_text') and value
        }
        safe, notes = mask_data(raw_overrides)
        symptom = base.get('symptom') or row['symptom']
        project_id = base['project_id'] if 'project_id' in base else row['project_id']
        product_version = safe.get('product_version') or base.get('product_version', '')
        reproduction = safe.get('reproduction') or base.get('reproduction', '')
        masked_log = safe['log_text'] if 'log_text' in safe else base.get('masked_log', '')
        redaction_notes = sorted(set((base.get('redaction_notes') or []) + notes))

        child_id = str(uuid4())
        self.store.create_session(
            child_id,
            project_id,
            symptom,
            parent_thread_id=thread_id,
            parent_checkpoint_id=request.checkpoint_id,
        )
        self.store.event(
            child_id,
            'forked',
            f'从会话 {thread_id[:8]} 检查点 {request.checkpoint_id[:8]} 分叉重跑',
            node='fork',
            checkpoint_id=request.checkpoint_id,
        )
        forked_state = {
            'thread_id': child_id,
            'project_id': project_id,
            'symptom': symptom,
            'product_version': product_version,
            'reproduction': reproduction,
            'masked_log': masked_log,
            'redaction_notes': redaction_notes,
            'evidence': [],
            'warnings': [],
            'report': None,
            'status': 'processing',
            'error': None,
            'case_id': None,
        }
        with self._lock(child_id):
            return self._invoke(child_id, forked_state)

    def view(self, thread_id):
        row = self.store.session(thread_id)
        snapshot = self.graph.get_state(self._config(thread_id))
        state = dict(snapshot.values)
        pending = next((item.value for task in snapshot.tasks for item in task.interrupts), None)
        status = ('awaiting_info' if pending['kind'] == 'need_info' else 'awaiting_confirmation') if pending else (
            'processing' if snapshot.next else state.get('status', 'processing'))
        latest_checkpoint_id = snapshot.config.get('configurable', {}).get('checkpoint_id')
        return {
            **row,
            **state,
            'status': status,
            'pending': pending,
            'report': state.get('report'),
            'attempts': self.store.attempts(thread_id),
            'events': self.store.events(thread_id),
            'checkpoint_backend': self.checkpoint_backend,
            'latest_checkpoint_id': latest_checkpoint_id,
        }

    def sessions(self):
        fields = (
            'thread_id', 'project_id', 'symptom', 'status', 'error', 'case_id',
            'parent_thread_id', 'parent_checkpoint_id', 'created_at', 'updated_at',
        )
        return [{key: value for key, value in self.view(row['thread_id']).items() if key in fields}
                for row in self.store.sessions()]

    def cases(self):
        return self.store.cases()

    def export(self, thread_id):
        return render_report(self.view(thread_id))

    def _collect(self, state):
        if missing := missing_fields(state):
            supplied = interrupt({'kind': 'need_info', 'missing': missing, 'log_guidance': LOG_GUIDANCE})
            return merge_supplement(state, supplied)
        return {'status': 'processing', 'error': None, 'report': None}

    def _retrieve(self, state):
        evidence, notes, warnings = collect_evidence(state, self.retriever, self.cases())
        knowledge_hits = sum(1 for item in evidence if item.get('kind') == 'knowledge')
        log_hits = sum(1 for item in evidence if item.get('kind') == 'log')
        case_hits = sum(1 for item in evidence if item.get('kind') == 'case')
        if state.get('project_id') and knowledge_hits == 0:
            warnings = [*warnings, '关联项目知识库检索命中 0 条片段，本次仅依据用户材料与日志分析。']
        self.store.event(
            state['thread_id'],
            'retrieved',
            f'取证完成：知识片段 {knowledge_hits} 条，日志分块 {log_hits} 段，历史案例 {case_hits} 条',
            node='retrieve',
        )
        return {'evidence': evidence, 'warnings': warnings, 'redaction_notes': sorted(set(state['redaction_notes'] + notes))}

    def _analyze(self, state):
        def record(model, attempt, status, latency, usage, error):
            if attempt is None:
                return self.store.begin_attempt(state['thread_id'], mask_text(model)[0])
            self.store.end_attempt(attempt, status, latency, usage, mask_text(error)[0] if error else None)

        payload = {key: state[key] for key in ('symptom', 'product_version', 'reproduction', 'evidence')}
        with tracing.run('support-analysis', input=payload, tags=['support', 'ticket'], session_id=state['thread_id']) as run:
            try:
                raw = self.model.analyze(payload, run.record(record))
                report = build_report(state, raw)
                self.store.event(
                    state['thread_id'],
                    'analyzed',
                    f"模型分析与证据引用校验通过（结论状态：{report['verification']['status']}）",
                    node='analyze',
                )
                run.finish(status='awaiting_confirmation', output=report)
                return {'report': report, 'status': 'awaiting_confirmation', 'error': None}
            except ValueError:
                error = '客服模型结构或引用校验未通过，未采纳该结果'
            except Exception:
                error = '客服模型分析未完成，请检查模型配置与调用记录后重试；脱敏材料已保存'
            self.store.event(state['thread_id'], 'failed', error, node='analyze')
            run.finish(status='failed', error=error)
        return {'report': None, 'status': 'failed', 'error': error}

    def _feedback(self, state):
        supplied = interrupt({'kind': 'confirmation', 'message': '请验证建议，再明确确认是否解决；仍有问题可继续补充资料。'})
        if supplied['action'] == 'supplement':
            return merge_supplement(state, supplied)
        tracing.score_session(state['thread_id'], 'resolved', supplied['resolved'])
        report = {**state['report'], 'confirmation': {'resolved': supplied['resolved'],
                  'resolution_note': supplied['resolution_note'], 'confirmed_at': now()}}
        return {'report': report, 'status': 'resolved' if supplied['resolved'] else 'unresolved'}

    def _save_case(self, state):
        return {'case_id': self.store.save_case(state), 'status': 'resolved'}
