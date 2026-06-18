# 调度大脑 (Workflow Conductor — 架构 §2 / §6)
"""
核心职责：
  1. 多线程隔离 (§6.1)：批量指令 → 每个对象一个独立 asyncio 任务，互不阻塞。
  2. 阈值熔断 (§6.2)：每条业务线用 Semaphore 限制最大并发，超出则排队，防资源击穿。
  3. 异步批处理：低风险静默通过，敏感节点挂起聚合，等人类批处理决策。
  4. Human-in-the-Loop：apply_decision 处理一键批准/驳回熔断。
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

from .infrastructure import Infrastructure
from .models import (
    BatchSubmission,
    DecisionRequest,
    PipelineType,
    RiskLevel,
    SandboxTask,
    TaskStatus,
)
from .pipelines import PIPELINE_REGISTRY, Pipeline
from .store import Store

# 每条业务线的最大并发数（阈值熔断 — 防止高并发击穿资源）
LINE_CONCURRENCY = {
    PipelineType.SOCIAL_MARKETING: 30,
    PipelineType.LIVE_CLIPPING: 12,
    PipelineType.VOICE_AUDIT: 200,
}


class WorkflowConductor:
    def __init__(self) -> None:
        self.infra = Infrastructure()
        self.tasks: dict[str, SandboxTask] = {}                 # 全量任务表
        self.batches: dict[str, list[str]] = {}                 # batch_id -> task_ids
        self.batch_meta: dict[str, dict] = {}                   # batch_id -> {pipeline, ts}
        self._pipelines: dict[PipelineType, Pipeline] = {
            pt: cls(self.infra) for pt, cls in PIPELINE_REGISTRY.items()
        }
        self._sems: dict[PipelineType, asyncio.Semaphore] = {
            pt: asyncio.Semaphore(n) for pt, n in LINE_CONCURRENCY.items()
        }
        self._running: set[asyncio.Task] = set()
        self.store = Store()
        self._load_from_store()

    def _load_from_store(self) -> None:
        """启动时从 SQLite 恢复任务与批次到内存（改进建议 P1-1）"""
        for bid, pipeline, ts in self.store.load_batches():
            self.batches.setdefault(bid, [])
            try:
                self.batch_meta[bid] = {"pipeline": PipelineType(pipeline),
                                        "ts": datetime.fromisoformat(ts)}
            except ValueError:
                continue
        for task in self.store.load_tasks():
            self.tasks[task.id] = task
            self.batches.setdefault(task.batch_id, [])
            if task.id not in self.batches[task.batch_id]:
                self.batches[task.batch_id].append(task.id)

    def persist(self, task: SandboxTask) -> None:
        """write-through：任务状态变更即时落库"""
        self.store.save_task(task)

    # ---------- 提交批量任务 ----------
    async def submit_batch(self, sub: BatchSubmission) -> str:
        """为批次内每个对象创建独立线程并发执行（不等待全部完成即返回 batch_id）"""
        batch_id = f"{sub.pipeline.name[:3]}-{datetime.now():%Y%m%d}-{uuid.uuid4().hex[:4]}"
        self.batches[batch_id] = []
        self.batch_meta[batch_id] = {"pipeline": sub.pipeline, "ts": datetime.now()}
        self.store.save_batch(batch_id, sub.pipeline.value, datetime.now().isoformat())

        for subject in sub.subjects:
            task = SandboxTask(
                pipeline=sub.pipeline, batch_id=batch_id,
                subject=subject, payload=dict(sub.payload),
            )
            self.tasks[task.id] = task
            self.batches[batch_id].append(task.id)
            self.persist(task)
            # 每个对象一个独立 asyncio 线程 → 多线程隔离
            at = asyncio.create_task(self._run_thread(task))
            self._running.add(at)
            at.add_done_callback(self._running.discard)

        return batch_id

    # ---------- 单线程执行（隔离 + 熔断 + 防阻塞）----------
    async def _run_thread(self, task: SandboxTask) -> None:
        pipeline = self._pipelines[task.pipeline]
        sem = self._sems[task.pipeline]
        async with sem:  # 阈值熔断：超出并发上限的线程在此排队
            task.status = TaskStatus.RUNNING
            try:
                await pipeline.run_presteps(task)
                # run_presteps 内部已 flag_sensitive / _mark_safe → 状态置为 SUSPENDED
            except Exception as exc:  # 单线程报错隔离，绝不阻塞其他线程 (§6.1)
                task.status = TaskStatus.FAILED
                task.error = str(exc)
                task.log("异常", f"线程报错挂起：{exc}")
            finally:
                self.persist(task)

    async def wait_batch(self, batch_id: str) -> None:
        """等待该批次所有线程跑到闸口（仅用于演示/同步查看，可选）"""
        ids = set(self.batches.get(batch_id, []))
        while any(self.tasks[i].status == TaskStatus.RUNNING or
                  self.tasks[i].status == TaskStatus.PENDING for i in ids):
            await asyncio.sleep(0.02)

    # ---------- 人类批处理决策 (Human-in-the-Loop) ----------
    def apply_decision(self, req: DecisionRequest) -> dict:
        ids = self.batches.get(req.batch_id, [])
        if not ids:
            raise KeyError(f"批次不存在: {req.batch_id}")

        approved, rejected = [], []
        approve_set = set(req.approve_task_ids)
        for tid in ids:
            t = self.tasks[tid]
            if t.status != TaskStatus.SUSPENDED:
                continue
            if t.risk == RiskLevel.SAFE and req.approve_safe:
                t.status = TaskStatus.APPROVED
                self._finalize(t)
                approved.append(tid)
            elif t.risk == RiskLevel.SENSITIVE:
                if tid in approve_set:           # 人工微调后单独放行
                    t.status = TaskStatus.APPROVED
                    self._finalize(t)
                    approved.append(tid)
                elif req.reject_sensitive:       # 驳回并熔断
                    t.status = TaskStatus.REJECTED
                    t.log("决策", "人类驳回并熔断")
                    self.persist(t)
                    rejected.append(tid)
        return {"batch_id": req.batch_id, "approved": approved, "rejected": rejected}

    def _finalize(self, task: SandboxTask) -> None:
        """放行后落地动作：分发 / 汇入微调引擎 等闸口后步骤"""
        task.status = TaskStatus.COMPLETED
        if task.pipeline == PipelineType.SOCIAL_MARKETING:
            task.log("分发", "一键多渠道分发完成")
        elif task.pipeline == PipelineType.LIVE_CLIPPING:
            task.log("分发", "矩阵号一键分发带货完成")
        elif task.pipeline == PipelineType.VOICE_AUDIT:
            kind = task.payload.get("dataset_kind", "SFT")
            task.log("进化", f"{kind} 样本已汇入 项目8 微调引擎，模型迭代触发")
        self.persist(task)
