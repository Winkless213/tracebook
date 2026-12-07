import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from langgraph.checkpoint.sqlite import SqliteSaver


@dataclass
class ManagedCheckpointer:
    saver: Any
    backend: str
    close: Callable[[], None]


def open_checkpointer(root: Path, postgres_url: str | None = None) -> ManagedCheckpointer:
    """打开 LangGraph 检查点存储：默认 SQLite WAL，配置 SUPPORT_POSTGRES_URL 时切换 PostgreSQL。"""
    url = (postgres_url if postgres_url is not None else os.getenv('SUPPORT_POSTGRES_URL', '')).strip()
    if not url:
        connection = sqlite3.connect(Path(root) / 'checkpoints.sqlite', check_same_thread=False)
        saver = SqliteSaver(connection)
        saver.setup()
        return ManagedCheckpointer(saver=saver, backend='sqlite', close=connection.close)

    if not url.startswith(('postgresql://', 'postgres://')):
        raise ValueError('SUPPORT_POSTGRES_URL 必须以 postgres:// 或 postgresql:// 开头')
    try:
        from langgraph.checkpoint.postgres import PostgresSaver
    except ImportError as exc:
        raise RuntimeError('已配置 SUPPORT_POSTGRES_URL，请先安装 requirements-postgres.txt（langgraph-checkpoint-postgres）') from exc

    context = PostgresSaver.from_conn_string(url)
    saver = context.__enter__()
    try:
        saver.setup()
    except Exception:
        context.__exit__(None, None, None)
        raise
    return ManagedCheckpointer(saver=saver, backend='postgres', close=lambda: context.__exit__(None, None, None))
