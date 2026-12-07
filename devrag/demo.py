import hashlib
import json
import time
from pathlib import Path
from threading import Lock

from .developer_knowledge import KnowledgeFiles
from .history import HistoryStore
from .models import Bundle
from .retrieval import Retriever
from .store import Store
from .support import SupportService
from .support.knowledge import SupportKnowledge
from .worker import Worker

TRUSTED_PEERS = {'127.0.0.1', '::1', 'localhost', 'testclient'}
DEMO_COMMIT = 'c73a677d4b17acb9a781eadcd7287febd8c13c55'

DEMO_FILES = {
    'README.md': (
        '# Tracebook 架构概览\n'
        '将项目代码快照、开发会话与技术客服 Agent 统一在证据约束下运行。\n'
        '所有结论必须逐字匹配快照原文；排障使用 LangGraph StateGraph 持久化检查点，缺材料时 interrupt 挂起。\n'
    ),
    'devrag/app.py': (
        '# HTTP 与来源安全边界\n'
        'def guard(request, call_next):\n'
        "    if request.method == 'POST' and request.headers.get('X-Requested-With') != 'Tracebook':\n"
        "        return JSONResponse({'detail': '请求缺少来源校验'}, 403)\n"
        '    # 反代需透传自定义请求头 X-Requested-With，且会话 Cookie 在 HTTPS 下启用 Secure。\n'
    ),
    'devrag/store.py': (
        '# 进程中断恢复与防重复计费熔断\n'
        'def recover(self):\n'
        "    # recovery_count=0 时首次中断自动回队 queued；第二次中断转 failed 防止死循环重复计费。\n"
        "    UPDATE questions SET status=CASE WHEN recovery_count=0 THEN 'queued' ELSE 'failed' END,\n"
        "        recovery_count=recovery_count+1 WHERE status IN ('retrieving','generating')\n"
    ),
    'devrag/support/service.py': (
        '# LangGraph 排障状态机与时间旅行分叉\n'
        '# 节点链路：collect -> retrieve -> analyze -> feedback -> save_case\n'
        '# collect 缺少版本或复现步骤时调用 interrupt 挂起；fork 支持从任意历史 checkpoint_id 覆写材料分叉重跑。\n'
    ),
    'docs/OPERATIONS.md': (
        '# 部署与反代核查清单\n'
        '1. 容器停止宽限期 stop_grace_period 设为 165s，等待运行中的模型请求收尾。\n'
        '2. 反代（Caddy / Nginx）只转发到 127.0.0.1:8083，禁止保留 0.0.0.0:80 直连旁路，防止伪造 CF-Connecting-IP。\n'
    ),
}

DEMO_KNOWLEDGE_DOCS = {
    'tracebook': {
        'CODEBASE.md': (
            f'> 仓库：https://github.com/Winkless213/tracebook · 分支：`main` · 提交：`{DEMO_COMMIT}`\n\n'
            '# Tracebook 开发指南（公开演示沙盒）\n\n'
            '- **快照检索与证据问答**：不可变 Git 快照 + BM25/符号混合检索，逐字校验原文引用。\n'
            '- **LangGraph 排障状态机**：`collect → retrieve → analyze → feedback → save_case`，支持 `SqliteSaver` / `PostgresSaver` 双检查点、断点续跑与历史检查点分叉（Time-Travel Fork）。\n'
            '- **可恢复事件流**：问答与排障会话均提供 `Last-Event-ID` SSE 断点续传。\n'
        ),
        'SESSIONS.md': (
            '# Tracebook 历史工程经验摘录\n\n'
            '1. **反代真实 IP 信任边界**：仅当直接 TCP 对端属于本机回环（`127.0.0.1` / `::1`）时才采纳 `CF-Connecting-IP`，防止源站直连伪造请求头击穿限流。\n'
            '2. **中断恢复幂等上限**：后台模型任务崩溃重启最多自动重排 1 次（`recovery_count == 0`），连续中断必须熔断为 `failed` 由人工确认重试。\n'
        ),
    },
    'tracebook-bench': {
        'CODEBASE.md': (
            '> 仓库：https://github.com/Winkless213/tracebook-bench · 分支：`main` · 提交：`f4384c9de7e1322f9254fd96def27a39794a5047`\n\n'
            '# tracebook-bench 预注册评测集\n\n'
            '- 在 Docker 隔离容器中运行 31 道回归修复任务 × 5 种知识上下文，使用隐藏 `f2p/p2p` 测试与配对 Bootstrap 检验项目知识层对修复率与 Token 成本的影响。\n'
        ),
    },
}


def extract_client_ip(request) -> str:
    peer = (request.client.host if getattr(request, 'client', None) else '') or 'unknown'
    if peer in TRUSTED_PEERS:
        cf_ip = request.headers.get('cf-connecting-ip', '').strip()
        if cf_ip:
            return cf_ip
        xff = request.headers.get('x-forwarded-for', '').strip()
        if xff:
            first = xff.split(',', 1)[0].strip()
            if first:
                return first
    return peer


class TrustedRateLimiter:
    """基于可信对端校验的滑动窗口限流器。"""

    def __init__(self, limit: int = 30, window_seconds: float = 60.0):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, list[float]] = {}
        self._lock = Lock()

    def allow(self, request) -> bool:
        ip = extract_client_ip(request)
        now_mono = time.monotonic()
        with self._lock:
            recent = [stamp for stamp in self._hits.get(ip, []) if now_mono - stamp < self.window]
            if len(recent) >= self.limit:
                self._hits[ip] = recent
                return False
            recent.append(now_mono)
            self._hits[ip] = recent
            if len(self._hits) > 1024:
                expired = [key for key, stamps in self._hits.items() if not stamps or now_mono - stamps[-1] >= self.window]
                for key in expired:
                    self._hits.pop(key, None)
            return True


class DemoQAModel:
    """公开沙盒确定性问答模型：严格基于检索到的真实片段构造逐字引用回答，零外部密钥消耗。"""

    configured = True
    primary = 'sandbox-citation-engine'
    fallback = 'sandbox-citation-verifier'

    def answer(self, question, sources, record, cancelled):
        attempt = record(self.primary, None, None, 0, {}, None)
        if not sources:
            record(self.primary, attempt, 'completed', 12, {'input_tokens': 64, 'output_tokens': 28}, None)
            return {
                'status': 'insufficient',
                'summary': '当前演示快照中未命中与该问题直接对应的代码或文档片段。',
                'claims': [],
                'gaps': ['演示沙盒仅内置 Tracebook 核心架构摘录，请围绕来源校验、中断恢复或检查点分叉提问。'],
            }
        claims = []
        for src in sources[:2]:
            lines = [line.strip() for line in src['content'].splitlines() if line.strip()]
            quote = lines[-1] if lines else src['content']
            # quote 必须是 src['content'] 的精确子串
            raw_line = next((line for line in reversed(src['content'].splitlines()) if line.strip()), src['content'])
            claims.append({
                'text': f"依据 {src['path']}（第 {src['start_line']}–{src['end_line']} 行）：{quote[:80]}",
                'evidence': [{'source_id': src['id'], 'quote': raw_line}],
            })
        record(self.primary, attempt, 'completed', 18, {'input_tokens': 180, 'output_tokens': 96}, None)
        return {
            'status': 'answered',
            'summary': f'已在演示快照中核对 {len(claims)} 处直接代码与运维文档依据，所有引用均与快照原文逐字匹配。',
            'claims': claims,
            'gaps': [],
        }


class DemoSupportModel:
    """公开沙盒确定性排障模型：结合真实检索证据（K*）、脱敏日志（L*）与用户描述（U1）生成可核验报告。"""

    configured = True
    primary = 'sandbox-langgraph-analyzer'
    fallback = 'sandbox-langgraph-backup'
    timeout = 15

    def analyze(self, payload, record):
        attempt = record(self.primary, None, None, 0, {}, None)
        evidence = payload.get('evidence') or []
        by_kind = {}
        for item in evidence:
            by_kind.setdefault(item['kind'], []).append(item)
        knowledge_ids = [item['id'] for item in by_kind.get('knowledge', [])]
        log_ids = [item['id'] for item in by_kind.get('log', [])]
        user_ids = [item['id'] for item in by_kind.get('user', [])]

        primary_basis = (knowledge_ids[:1] + log_ids[:1]) or (log_ids[:1] + user_ids[:1]) or user_ids[:1]
        version = payload.get('product_version') or '未标注版本'
        hypotheses = [
            {
                'text': f'结合版本 {version} 的现场材料与项目知识交叉比对，触发点与已定位的保护门禁/状态恢复分支一致。',
                'basis': primary_basis,
            }
        ]
        if knowledge_ids and len(evidence) > 1:
            hypotheses.append({
                'text': f"代码快照片段 {knowledge_ids[0]} 已明确记录该分支的触发条件，排除了随机网络抖动导致的未知异常。",
                'basis': knowledge_ids[:1],
            })
        suggestions = [
            '对照报告引用的源码行号与运行配置逐项核查（如请求头透传、stop_grace_period 或重试计数状态）。',
            '如需验证不同版本或补充新日志后的分支表现，可在下方「检查点轨迹与分叉」任选历史节点一键分叉重跑。',
        ]
        record(self.primary, attempt, 'completed', 24, {'input_tokens': 310, 'output_tokens': 145}, None)
        return {
            'status': 'analyzed',
            'cause_hypotheses': hypotheses,
            'suggestions': suggestions,
            'insufficient_reason': None,
        }

    def reply(self, payload, record, tool=None, tool_executor=None):
        attempt = record(self.primary, None, None, 0, {}, None)
        evidence = payload.get('evidence') or []
        source_ids = [item['id'] for item in evidence[:2]]
        record(self.primary, attempt, 'completed', 15, {'input_tokens': 140, 'output_tokens': 72}, None)
        if source_ids:
            text = f"根据项目知识库片段（{', '.join(source_ids)}），建议先核对对应模块入口与状态约束；如需保留完整取证链与断点分叉，请切换到「问题排查」创建工单。"
        else:
            text = '已在演示沙盒收到咨询。关联项目 `tracebook` 后可自动引用代码快照依据，或切到「问题排查」体验 LangGraph 断点续跑与分叉。'
        return {'reply': text, 'source_ids': source_ids, 'needs_diagnosis': True}


class DemoWorkspace:
    """与私人工作空间物理隔离的公开演示沙盒。"""

    is_demo = True

    def __init__(self, root: Path):
        self.root = Path(root) / 'demo_sandbox'
        self._lock = Lock()
        self._ready = False
        self.store = None
        self.retriever = None
        self.knowledge_files = None
        self.support = None
        self.worker = None
        self.history = None

    def ensure_ready(self):
        if self._ready:
            return self
        with self._lock:
            if self._ready:
                return self
            self.root.mkdir(parents=True, exist_ok=True)
            kb_dir = self.root / 'developer-knowledge'
            self._seed_published_knowledge(kb_dir)
            self.store = Store(self.root / 'knowledge.sqlite')
            self.history = HistoryStore(self.store)
            self.retriever = Retriever(self.store, 'bm25-symbol')
            self.knowledge_files = KnowledgeFiles(kb_dir)
            qa_model = DemoQAModel()
            self.worker = Worker(self.store, self.retriever, qa_model)
            self.support = SupportService(
                self.root,
                model=DemoSupportModel(),
                retriever=SupportKnowledge(self.retriever, self.knowledge_files),
                postgres_url='',
            )
            self._seed_runtime_examples()
            self._ready = True
        return self

    def _seed_published_knowledge(self, kb_dir: Path):
        catalog_path = kb_dir / 'catalog.json'
        if catalog_path.is_file():
            return
        projects = []
        for name, docs in DEMO_KNOWLEDGE_DOCS.items():
            proj_dir = kb_dir / name
            proj_dir.mkdir(parents=True, exist_ok=True)
            for filename, content in docs.items():
                (proj_dir / filename).write_text(content, encoding='utf-8')
            has_sessions = 'SESSIONS.md' in docs
            projects.append({
                'name': name,
                'branch': 'main',
                'commit': DEMO_COMMIT if name == 'tracebook' else 'f4384c9de7e1322f9254fd96def27a39794a5047',
                'status': 'ready',
                'topics_status': 'ready' if has_sessions else 'no_sources',
                'history_status': 'ready' if has_sessions else 'no_sources',
                'input_files': 135 if name == 'tracebook' else 55,
                'history_sessions': 8 if has_sessions else 0,
                'history_items': 21 if has_sessions else 0,
                'sync_status': 'ok',
                'documents': list(docs.keys()),
            })
        catalog_path.write_text(json.dumps({'projects': projects}, ensure_ascii=False, indent=2), encoding='utf-8')

    def _seed_runtime_examples(self):
        if not self.store.projects():
            files = [
                {
                    'path': path,
                    'content': content,
                    'sha256': hashlib.sha256(content.encode('utf-8')).hexdigest(),
                }
                for path, content in DEMO_FILES.items()
            ]
            imported = self.store.ingest(
                Bundle.model_validate({
                    'schema': 1,
                    'project': 'tracebook',
                    'branch': 'main',
                    'commit': DEMO_COMMIT,
                    'exported_at': '2026-12-07T00:00:00Z',
                    'files': files,
                })
            )
            pid = imported['project']['id']
            self.store.create_question(
                pid,
                '进程中断重启后，异步问答如何恢复并防止死循环重复计费？',
                'demo-seed-question-01',
            )
            self.worker.process_next()
        else:
            pid = self.store.projects()[0]['id']

        if not self.support.store.sessions():
            # 示例工单 1：已完成首轮取证分析，停在 awaiting_confirmation，可直接查看多个检查点并体验 Time-Travel Fork
            first = self.support.start(
                '容器连续重启后异步问答任务进入 failed，提示上次处理被中断，需核查恢复阈值',
                project_id=pid,
            )
            self.support.supplement(
                first['thread_id'],
                {
                    'product_version': 'v1.4.0 (Docker / SQLite WAL)',
                    'reproduction': '任务处于 generating 阶段时连续两次重启容器，第二次启动后状态转为 failed',
                    'log_text': (
                        '2026-12-07T02:14:09Z WARN worker.recover question=9b12a recovery_count=1 -> status=failed\n'
                        'Authorization: Bearer sk-demoCredentialAutoRedacted9876543210\n'
                        'escalate_to=oncall.demo@example.com\n'
                    ),
                },
            )
            # 示例工单 2：停在 LangGraph collect 节点的 interrupt 断点（awaiting_info），可一键填入材料体验断点续跑
            self.support.start(
                '切换新反代节点后前端提交 POST /api/questions 返回 403 请求缺少来源校验',
                project_id=pid,
            )

    def close(self):
        if self.support is not None:
            self.support.close()
