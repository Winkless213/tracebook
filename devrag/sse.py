import asyncio
import json
import time

from fastapi import Request
from fastapi.responses import StreamingResponse

QUESTION_TERMINAL = {'completed', 'failed', 'cancelled'}
SUPPORT_REST = {'awaiting_info', 'awaiting_confirmation', 'resolved', 'unresolved', 'failed'}


def parse_last_event_id(request: Request, query_last_id: int | None = None) -> int:
    raw = request.headers.get('last-event-id', '').strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            return 0
    return max(0, int(query_last_id or 0))


def format_sse(event: str, data: dict, event_id: int | None = None) -> str:
    lines = []
    if event_id is not None:
        lines.append(f'id: {event_id}')
    lines.append(f'event: {event}')
    lines.append('data: ' + json.dumps(data, ensure_ascii=False, separators=(',', ':')))
    return '\n'.join(lines) + '\n\n'


def sse_response(generator) -> StreamingResponse:
    return StreamingResponse(
        generator,
        media_type='text/event-stream',
        headers={
            'Cache-Control': 'no-cache, no-store',
            'X-Accel-Buffering': 'no',
        },
    )


async def stream_question_events(store, identifier: str, *, after_id: int = 0, poll_interval: float = 0.2, max_seconds: float = 30.0):
    cursor = max(0, after_id)
    deadline = time.monotonic() + max_seconds
    while True:
        status, batch = await asyncio.to_thread(store.events_since, identifier, cursor)
        for item in batch:
            cursor = item['id']
            yield format_sse('step', {**item, 'status': status}, event_id=cursor)
        if status in QUESTION_TERMINAL:
            yield format_sse('end', {'status': status, 'last_event_id': cursor}, event_id=cursor or None)
            return
        if time.monotonic() >= deadline:
            yield format_sse('keepalive', {'status': status, 'last_event_id': cursor}, event_id=cursor or None)
            return
        await asyncio.sleep(poll_interval)


async def stream_support_events(service, thread_id: str, *, after_id: int = 0, poll_interval: float = 0.2, max_seconds: float = 30.0):
    cursor = max(0, after_id)
    deadline = time.monotonic() + max_seconds
    while True:
        status, batch = await asyncio.to_thread(service.events_since, thread_id, cursor)
        for item in batch:
            cursor = item['id']
            yield format_sse('step', {**item, 'status': status}, event_id=cursor)
        if status in SUPPORT_REST:
            yield format_sse('end', {'status': status, 'last_event_id': cursor}, event_id=cursor or None)
            return
        if time.monotonic() >= deadline:
            yield format_sse('keepalive', {'status': status, 'last_event_id': cursor}, event_id=cursor or None)
            return
        await asyncio.sleep(poll_interval)
