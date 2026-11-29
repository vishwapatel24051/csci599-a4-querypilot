"""Connections per role. Each module gets only the role it needs:
agent tools -> agent_ro, sandbox tester -> sandbox_runner, executor -> executor, memory -> memory_app.
"""
from __future__ import annotations

from contextlib import contextmanager

import psycopg

from .config import get_settings


@contextmanager
def connect(role: str, dbname: str | None = None, autocommit: bool = True):
    conn = psycopg.connect(get_settings().dsn(role, dbname), autocommit=autocommit, connect_timeout=10)
    try:
        yield conn
    finally:
        conn.close()
