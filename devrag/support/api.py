from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from ..sse import parse_last_event_id, sse_response, stream_support_events
from .schemas import LOG_LIMIT, ChatMessage, SessionConfirm, SessionFork, SessionStart, SessionSupplement


def support_router(service_resolver):
    router = APIRouter(prefix='/api/support')

    def resolve(request: Request):
        return service_resolver(request) if callable(service_resolver) else service_resolver

    @router.get('/projects')
    def projects(request: Request):
        service = resolve(request)
        return {
            'projects': service.retriever.projects(),
            'model_configured': bool(getattr(service.model, 'configured', True)),
            'checkpoint_backend': getattr(service, 'checkpoint_backend', 'sqlite'),
            'log_limit': LOG_LIMIT,
            'analysis_timeout_ms': int(getattr(service.model, 'timeout', 120) * 2000 + 65000),
        }

    @router.get('/conversations')
    def conversations(request: Request):
        return resolve(request).store.conversations()

    @router.get('/conversations/{conversation_id}')
    def conversation(conversation_id: UUID, request: Request):
        return resolve(request).chat.view(str(conversation_id))

    @router.post('/conversations/{conversation_id}/messages')
    def message(conversation_id: UUID, body: ChatMessage, request: Request):
        return resolve(request).chat.send(str(conversation_id), body.model_dump(mode='json'))

    @router.post('/conversations/{conversation_id}/retry')
    def retry_conversation(conversation_id: UUID, request: Request):
        return resolve(request).chat.retry(str(conversation_id))

    @router.post('/sessions', status_code=201)
    def start(body: SessionStart, request: Request):
        return resolve(request).start(**body.model_dump())

    @router.get('/sessions')
    def sessions(request: Request):
        return resolve(request).sessions()

    @router.get('/sessions/{thread_id}')
    def session(thread_id: str, request: Request):
        return resolve(request).view(thread_id)

    @router.get('/sessions/{thread_id}/checkpoints')
    def checkpoints(thread_id: str, request: Request):
        return resolve(request).checkpoints(thread_id)

    @router.post('/sessions/{thread_id}/fork', status_code=201)
    def fork(thread_id: str, body: SessionFork, request: Request):
        return resolve(request).fork(thread_id, body.model_dump(exclude_none=True))

    @router.get('/sessions/{thread_id}/stream')
    async def stream_session(thread_id: str, request: Request, last_event_id: int | None = Query(default=None, ge=0)):
        service = resolve(request)
        service.store.session(thread_id)
        after_id = parse_last_event_id(request, last_event_id)
        return sse_response(stream_support_events(service, thread_id, after_id=after_id))

    @router.post('/sessions/{thread_id}/supplement')
    def supplement(thread_id: str, body: SessionSupplement, request: Request):
        return resolve(request).supplement(thread_id, body.model_dump(exclude_none=True))

    @router.post('/sessions/{thread_id}/confirm')
    def confirm(thread_id: str, body: SessionConfirm, request: Request):
        return resolve(request).confirm(thread_id, **body.model_dump())

    @router.post('/sessions/{thread_id}/retry')
    def retry(thread_id: str, request: Request):
        return resolve(request).retry(thread_id)

    @router.get('/sessions/{thread_id}/export')
    def export(thread_id: str, request: Request):
        return Response(
            resolve(request).export(thread_id),
            media_type='text/markdown; charset=utf-8',
            headers={'Content-Disposition': f'attachment; filename="support-{thread_id}.md"'},
        )

    @router.get('/cases')
    def cases(request: Request):
        return resolve(request).cases()

    return router
