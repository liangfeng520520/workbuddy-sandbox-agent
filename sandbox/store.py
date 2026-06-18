# SQLite 持久化层 (改进建议 P1-1)
"""
write-through 持久化：tasks / token_records 即时落库，启动时加载回内存。

设计原则：
  - 库只作持久层，不改变现有内存编排逻辑（conductor.tasks / workbench.tokens 仍是真相源）。
  - SandboxTask / TokenRecord 用 Pydantic 的 JSON 序列化整体存取，schema 演进无痛。
  - 路径经 SANDBOX_DB 环境变量覆盖，测试用临时库。
  - 同步 sqlite3（写入轻量、加锁短），不引入额外异步依赖。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Optional

from .models import SandboxTask, TokenRecord

DEFAULT_DB = "sandbox_data/sandbox.db"


class Store:
    def __init__(self, db_path: Optional[str] = None) -> None:
        self.path = db_path or os.getenv("SANDBOX_DB", DEFAULT_DB)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False：FastAPI 多线程/async 下复用同一连接
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id          TEXT PRIMARY KEY,
                batch_id    TEXT,
                pipeline    TEXT,
                owner       TEXT,
                status      TEXT,
                updated_at  TEXT,
                data        TEXT NOT NULL      -- SandboxTask 完整 JSON
            );
            CREATE TABLE IF NOT EXISTS batches (
                batch_id    TEXT PRIMARY KEY,
                pipeline    TEXT,
                ts          TEXT
            );
            CREATE TABLE IF NOT EXISTS token_records (
                rowid_      INTEGER PRIMARY KEY AUTOINCREMENT,
                employee    TEXT,
                pipeline    TEXT,
                agent       TEXT,
                action      TEXT,
                task_id     TEXT,
                ts          TEXT,
                data        TEXT NOT NULL      -- TokenRecord 完整 JSON
            );
            """
        )
        self._conn.commit()

    # ---------- 写入（write-through）----------
    def save_task(self, task: SandboxTask) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO tasks (id,batch_id,pipeline,owner,status,updated_at,data) "
            "VALUES (?,?,?,?,?,?,?)",
            (task.id, task.batch_id, task.pipeline.value, task.owner_employee,
             task.status.value, task.updated_at.isoformat(),
             task.model_dump_json()),
        )
        self._conn.commit()

    def save_batch(self, batch_id: str, pipeline: str, ts: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO batches (batch_id,pipeline,ts) VALUES (?,?,?)",
            (batch_id, pipeline, ts),
        )
        self._conn.commit()

    def save_token(self, rec: TokenRecord) -> None:
        self._conn.execute(
            "INSERT INTO token_records (employee,pipeline,agent,action,task_id,ts,data) "
            "VALUES (?,?,?,?,?,?,?)",
            (rec.employee, rec.pipeline.value, rec.agent, rec.action,
             rec.task_id, rec.ts.isoformat(), rec.model_dump_json()),
        )
        self._conn.commit()

    # ---------- 启动加载 ----------
    def load_tasks(self) -> list[SandboxTask]:
        rows = self._conn.execute("SELECT data FROM tasks").fetchall()
        return [SandboxTask.model_validate_json(r[0]) for r in rows]

    def load_batches(self) -> list[tuple[str, str, str]]:
        return self._conn.execute("SELECT batch_id,pipeline,ts FROM batches").fetchall()

    def load_tokens(self) -> list[TokenRecord]:
        rows = self._conn.execute(
            "SELECT data FROM token_records ORDER BY rowid_").fetchall()
        return [TokenRecord.model_validate_json(r[0]) for r in rows]

    def close(self) -> None:
        self._conn.close()
