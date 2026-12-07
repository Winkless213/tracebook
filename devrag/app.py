import asyncio
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from filelock import FileLock
from pydantic import Field

from .auth import Auth
from .demo import DemoWorkspace, TrustedRateLimiter
from .developer_knowledge import KnowledgeFiles
from .distill import Distiller, HistoryWorker
from .history import DistillRequest, HistoryProject, HistoryStore, SyncBatch
from .llm import LLM
from .models import Bundle, Question, Search, Strict
from .retrieval import VECTOR_METHODS, Retriever
from .semantic import LocalModels
from .sse import parse_last_event_id, sse_response, stream_question_events
from .store import Store
from .support import SupportService
from .support.api import support_router
from .support.knowledge import SupportKnowledge
from .worker import Worker

SAMPLES = [
    {'id': 'flow', 'title': '核心流程', 'description': '从代码和文档定位入口', 'question': '这个项目从请求进入到生成回答的核心流程是什么？请核对代码与文档并给出具体入口。'},
    {'id': 'fallback', 'title': '故障恢复', 'description': '核对已经实现的故障处理', 'question': '调用模型失败时怎样处理？请核对代码与文档中的重试和备用模型机制。'},
    {'id': 'release', 'title': '发布证据', 'description': '区分验证记录与计划', 'question': '项目的部署与验证流程是什么？哪些已有证据，哪些只是计划？'},
    {'id': 'missing', 'title': '知识边界', 'description': '检查库内没有依据的请求', 'question': '这个项目现在的生产系统在线用户数和今天的真实付费转化率是多少？'},
]


class Login(Strict):
    password: str = Field(max_length=300)


class BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('method') != 'POST':
            return await self.app(scope, receive, send)
        chunks, size = [], 0
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            size += len(message.get('body', b''))
            if size > 3_000_000:
                return await JSONResponse({'detail': '请求超过3MB，请缩小快照范围'}, 413)(scope, receive, send)
            chunks.append(message)
            if not message.get('more_body'):
                break

        async def replay():
            return chunks.pop(0) if chunks else await receive()
        await self.app(scope, replay, send)


def create_app(data_dir=None, model=None, start_worker=True, distill_model=None, *, support_model=None, support_search=None):
    root = Path(data_dir or os.getenv('DATA_DIR', './data'))
    root.mkdir(parents=True, exist_ok=True)
    store = Store(root / 'knowledge.sqlite')
    method = os.getenv('RETRIEVAL_METHOD', 'bm25-symbol')
    models = LocalModels(os.getenv('FASTEMBED_CACHE_DIR') or root / 'models') if method in VECTOR_METHODS else None
    retriever, auth, llm = Retriever(store, method, models), Auth(), model or LLM()
    worker, stop = Worker(store, retriever, llm), threading.Event()
    history, distiller = HistoryStore(store), distill_model or Distiller()
    history_worker = HistoryWorker(history, distiller)
    knowledge_files = KnowledgeFiles(os.getenv('DEVELOPER_KNOWLEDGE_DIR', str(root / 'developer-knowledge')))
    support = SupportService(root, support_model, SupportKnowledge(retriever, knowledge_files), support_search)
    owner_ws = SimpleNamespace(
        is_demo=False,
        store=store,
        retriever=retriever,
        knowledge_files=knowledge_files,
        support=support,
        history=history,
        worker=worker,
        llm=llm,
    )
    demo = DemoWorkspace(root)
    demo_limiter = TrustedRateLimiter(limit=int(os.getenv('DEMO_WRITE_RPM', '30')), window_seconds=60.0)

    def resolve_workspace(request: Request):
        if auth.valid(request.cookies.get('tracebook_session')):
            return owner_ws
        if request.cookies.get('tracebook_demo') == '1':
            return demo.ensure_ready()
        return None

    @asynccontextmanager
    async def lifespan(app):
        lock = FileLock(root / 'worker.lock')
        lock.acquire(timeout=0)
        thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
        history_thread = threading.Thread(target=history_worker.run, args=(stop,), daemon=True)
        if start_worker:
            thread.start()
            history_thread.start()
        try:
            yield
        finally:
            stop.set()
            if start_worker:
                await asyncio.gather(asyncio.to_thread(thread.join, 155), asyncio.to_thread(history_thread.join, 155))
            lock.release()
            support.close()
            demo.close()

    app = FastAPI(title='Tracebook', lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.store, app.state.worker = store, worker
    app.state.history, app.state.history_worker = history, history_worker
    app.state.support = support
    app.state.demo = demo
    app.include_router(support_router(lambda request: resolve_workspace(request).support))
    app.add_middleware(BodyLimit)

    @app.middleware('http')
    async def guard(request, call_next):
        path = request.url.path
        public = {'/api/info', '/api/session', '/api/login', '/api/demo/enter'}
        if request.method == 'POST' and request.headers.get('X-Requested-With') != 'Tracebook':
            return JSONResponse({'detail': '请求缺少来源校验'}, 403)
        if path == '/api/demo/enter' and request.method == 'POST' and not demo_limiter.allow(request):
            return JSONResponse({'detail': '演示沙盒请求过于频繁，请稍后再试'}, 429)
        if path.startswith('/api/') and path not in public:
            ws = resolve_workspace(request)
            if ws is None:
                return JSONResponse({'detail': '请先登录'}, 401)
            request.state.workspace = ws
            if ws.is_demo:
                if path == '/api/import' or (path.startswith('/api/history/') and request.method == 'POST'):
                    return JSONResponse({'detail': '演示沙盒仅开放公开示例项目的检索、问答与排障体验'}, 403)
                if request.method == 'POST' and not demo_limiter.allow(request):
                    return JSONResponse({'detail': '演示沙盒请求过于频繁，请稍后再试'}, 429)
        response = await call_next(request)
        response.headers.update({'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY',
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'"})
        if path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(KeyError)
    async def missing(_request, _error):
        return JSONResponse({'detail': '项目、快照或记录不存在'}, 404)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, error):
        if request.url.path.startswith('/api/support/'):
            if '/conversations' in request.url.path:
                return JSONResponse({'detail': '问题须为 1–4000 字，公开搜索词不超过 160 字；请检查会话和请求编号'}, 422)
            # 默认校验错误含原始 input；客服日志即使校验失败也不能反射回响应。
            return JSONResponse({'detail': '客服输入格式或长度不符合要求；日志最多 64000 UTF-8 字节，确认结果须为布尔值'}, 422)
        return await request_validation_exception_handler(request, error)

    @app.exception_handler(ValueError)
    async def conflict(_request, error):
        return JSONResponse({'detail': str(error)}, 409)

    @app.get('/health')
    def health():
        with store.db() as db:
            db.execute('SELECT 1').fetchone()
        return {'status': 'ok', 'app': 'devrag', 'release': os.getenv('APP_RELEASE', 'dev')}

    @app.get('/api/info')
    def info(request: Request):
        ws = resolve_workspace(request)
        in_demo = bool(ws and ws.is_demo)
        return {
            'name': 'Tracebook',
            'release': os.getenv('APP_RELEASE', 'dev'),
            'provider_configured': True if in_demo else llm.configured,
            'primary_model': 'sandbox-citation-engine' if in_demo else llm.primary,
            'fallback_model': 'sandbox-citation-verifier' if in_demo else llm.fallback,
            'distill_configured': False if in_demo else distiller.configured,
            'distill_model': distiller.model,
            'demo_enabled': True,
            'checkpoint_backend': support.checkpoint_backend,
        }

    @app.get('/api/session')
    def session(request: Request):
        if auth.valid(request.cookies.get('tracebook_session')):
            return {'authenticated': True, 'demo': False}
        if request.cookies.get('tracebook_demo') == '1':
            return {'authenticated': True, 'demo': True}
        return {'authenticated': False, 'demo': False}

    @app.post('/api/login')
    def login(body: Login, request: Request):
        try:
            token = auth.login(body.password)
        except ValueError as exc:
            raise HTTPException(401, str(exc)) from None
        response = JSONResponse({'authenticated': True, 'demo': False})
        response.set_cookie('tracebook_session', token, httponly=True, samesite='strict', secure=request.url.scheme == 'https', max_age=28800)
        response.delete_cookie('tracebook_demo')
        return response

    @app.post('/api/demo/enter')
    def enter_demo(request: Request):
        demo.ensure_ready()
        response = JSONResponse({'authenticated': True, 'demo': True})
        response.set_cookie('tracebook_demo', '1', httponly=True, samesite='strict', secure=request.url.scheme == 'https', max_age=14400)
        response.delete_cookie('tracebook_session')
        return response

    @app.post('/api/logout')
    def logout():
        response = JSONResponse({'authenticated': False, 'demo': False})
        response.delete_cookie('tracebook_session')
        response.delete_cookie('tracebook_demo')
        return response

    @app.get('/api/projects')
    def projects(request: Request):
        return request.state.workspace.store.projects()

    @app.get('/api/developer-knowledge')
    def developer_knowledge(request: Request):
        return request.state.workspace.knowledge_files.catalog()

    @app.get('/api/developer-knowledge/{project}/documents/{name}')
    def developer_document(project: str, name: str, request: Request):
        return FileResponse(request.state.workspace.knowledge_files.document(project, name), media_type='text/markdown; charset=utf-8', filename=name)

    @app.get('/api/projects/{identifier}/snapshots')
    def snapshots(identifier: str, request: Request):
        ws_store = request.state.workspace.store
        ws_store.resolve(identifier)
        return ws_store.snapshots(identifier)

    @app.get('/api/projects/{identifier}/knowledge-map')
    def knowledge_map(identifier: str, request: Request, snapshot_id: str | None = None):
        return request.state.workspace.store.knowledge_map(identifier, snapshot_id)

    @app.post('/api/import')
    def ingest(bundle: Bundle, request: Request):
        return request.state.workspace.store.ingest(bundle)

    @app.get('/api/samples')
    def samples():
        return SAMPLES

    @app.get('/api/history/sessions')
    def history_sessions(project_id: str, request: Request):
        return request.state.workspace.history.sessions(project_id)

    @app.post('/api/history/projects')
    def history_project(body: HistoryProject, request: Request):
        return request.state.workspace.history.create_project(body.name)

    @app.get('/api/history/sessions/{identifier}')
    def history_session(identifier: str, request: Request, offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100)):
        return request.state.workspace.history.session(identifier, offset, limit)

    @app.get('/api/history/records/{identifier}')
    def history_record(identifier: str, request: Request):
        return request.state.workspace.history.record(identifier)

    @app.post('/api/history/sync')
    def history_sync(body: SyncBatch, request: Request):
        if body.auto_distill and not distiller.configured:
            raise HTTPException(503, '服务器尚未配置提炼模型，可关闭自动提炼后同步原文')
        return request.state.workspace.history.sync(body)

    @app.post('/api/history/sessions/{identifier}/distill')
    def history_distill(identifier: str, body: DistillRequest, request: Request):
        if not distiller.configured:
            raise HTTPException(503, '服务器尚未配置提炼模型；原文仍可检索')
        return request.state.workspace.history.enqueue(identifier, body.record_ids)

    @app.get('/api/history/jobs/{identifier}')
    def history_job(identifier: str, request: Request):
        return request.state.workspace.history.job(identifier)

    @app.post('/api/history/jobs/{identifier}/retry')
    def history_retry(identifier: str, request: Request):
        if not distiller.configured:
            raise HTTPException(503, '服务器尚未配置提炼模型')
        return request.state.workspace.history.action(identifier, 'retry')

    @app.post('/api/history/jobs/{identifier}/cancel')
    def history_cancel(identifier: str, request: Request):
        return request.state.workspace.history.action(identifier, 'cancel')

    @app.post('/api/search')
    def search(body: Search, request: Request):
        return request.state.workspace.retriever.search(body.project_id, body.question, body.snapshot_id, body.top_k)

    @app.post('/api/questions', status_code=201)
    def create(body: Question, request: Request, idempotency_key: str = Header(min_length=8, max_length=100)):
        ws = request.state.workspace
        if not ws.is_demo and not llm.configured:
            raise HTTPException(503, '服务器尚未配置模型；仍可使用仅检索')
        created = ws.store.create_question(body.project_id, body.question, idempotency_key, body.snapshot_id)
        if ws.is_demo:
            ws.worker.process_next()
            return ws.store.question(created['id'])
        return created

    @app.get('/api/questions')
    def questions(project_id: str, request: Request):
        ws_store = request.state.workspace.store
        return [{key: value for key, value in question.items() if key in {'id', 'project_id', 'question', 'status', 'created_at', 'updated_at', 'snapshot_id', 'commit', 'error', 'stale'}} for question in ws_store.questions(project_id)]

    @app.get('/api/questions/{identifier}')
    def question(identifier: str, request: Request):
        return request.state.workspace.store.question(identifier)

    @app.get('/api/questions/{identifier}/stream')
    async def stream_question(identifier: str, request: Request, last_event_id: int | None = Query(default=None, ge=0)):
        ws_store = request.state.workspace.store
        ws_store.question(identifier)
        after_id = parse_last_event_id(request, last_event_id)
        return sse_response(stream_question_events(ws_store, identifier, after_id=after_id))

    @app.post('/api/questions/{identifier}/retry')
    def retry(identifier: str, request: Request):
        ws = request.state.workspace
        updated = ws.store.action(identifier, 'retry')
        if ws.is_demo:
            ws.worker.process_next()
            return ws.store.question(identifier)
        return updated

    @app.post('/api/questions/{identifier}/cancel')
    def cancel(identifier: str, request: Request):
        return request.state.workspace.store.action(identifier, 'cancel')

    @app.get('/api/sources/{snapshot_id}')
    def source(snapshot_id: str, path: str, request: Request):
        return request.state.workspace.store.source(snapshot_id, path)

    @app.get('/api/questions/{identifier}/export')
    def export(identifier: str, request: Request):
        question = request.state.workspace.store.question(identifier)
        if question['status'] != 'completed':
            raise HTTPException(409, '尚无可导出结果')
        result = question['result']
        version = '资料类型：会话归档（无Git提交）' if question['origin'] == 'conversation' else '提交：' + question['commit']
        lines = ['# ' + question['question'], '', version, '结论状态：' + result['status'], '', result['summary']]
        for claim in result['claims']:
            lines.extend(['', '- ' + claim['text']])
            for evidence in claim['evidence']:
                source = next(item for item in question['sources'] if item['id'] == evidence['source_id'])
                lines.extend(['', f'  [{source["id"]}] {source["path"]}:{source["start_line"]}–{source["end_line"]}', '', '  > ' + evidence['quote'].replace('\n', '\n  > ')])
        if result['gaps']:
            lines.extend(['', '## 资料缺口', '', *['- ' + gap for gap in result['gaps']]])
        return Response('\n'.join(lines), media_type='text/markdown; charset=utf-8', headers={'Content-Disposition': f'attachment; filename="tracebook-{identifier}.md"'})

    frontend = Path(__file__).resolve().parents[1] / 'frontend' / 'dist'
    if (frontend / 'assets').exists():
        app.mount('/assets', StaticFiles(directory=frontend / 'assets'), name='assets')

    @app.get('/')
    def index():
        if not (frontend / 'index.html').exists():
            raise HTTPException(503, '前端尚未构建')
        return FileResponse(frontend / 'index.html')

    @app.get('/favicon.svg')
    def icon():
        path = frontend / 'favicon.svg'
        if not path.exists():
            raise HTTPException(404)
        return FileResponse(path)

    return app
