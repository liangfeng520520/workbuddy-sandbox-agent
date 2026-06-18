# 沙箱核心回归测试 (改进建议 P2-1)
"""
覆盖：
  - SQLite 持久化往返（重启恢复）
  - 日终统计按日期过滤
  - 业务线隔离
  - 离线降级 mock
  - 项目2 同步回写
  - 调度决策：安全批准 / 敏感驳回

运行：pytest tests/ -v
不依赖外部服务：用临时 SQLite + 离线的项目2（连接失败自动降级）。
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import uuid

import pytest

# 每个测试用独立临时库，避免污染
@pytest.fixture()
def fresh_env(monkeypatch):
    d = tempfile.mkdtemp()
    db = os.path.join(d, f"t_{uuid.uuid4().hex[:8]}.db")
    monkeypatch.setenv("SANDBOX_DB", db)
    # 指向一个必然离线的端口，确保走降级路径（不依赖真实项目2）
    monkeypatch.setenv("PROJECT2_BASE_URL", "http://127.0.0.1:59999")
    yield db


def _build():
    # 延迟导入：确保读到 fixture 设置的环境变量
    from sandbox.conductor import WorkflowConductor
    from sandbox.workbench import WorkbenchService
    c = WorkflowConductor()
    return c, WorkbenchService(c)


def run(coro):
    return asyncio.run(coro)


# ---------- 项目2 SOP 映射（小媒SOP与运营Agent节点映射.md）----------
def test_social_sop_has_seven_steps(fresh_env):
    from sandbox.agents import SOP_STEPS
    from sandbox.models import PipelineType
    steps = SOP_STEPS[PipelineType.SOCIAL_MARKETING]
    assert len(steps) == 7
    assert "Agent 完成" in steps[5]
    c, wb = _build()
    sop = wb.my_sop("emp_social")
    assert len(sop["steps"]) == 7
    c.store.close()


def test_compute_p2_sop_step_completed(fresh_env):
    from sandbox.workbench import WorkbenchService
    st = {
        "values": {
            "generated_topics": ["a", "b"],
            "selected_topic": "a",
            "article_content": "正文",
            "review_status": "approved",
            "image_urls": ["http://img/1.png"],
            "status": "completed",
        },
        "next_nodes": [],
        "is_completed": True,
        "node_metrics": [{"node_name": "generate_images", "total_tokens": 100}],
        "interrupt_info": None,
    }
    step, done = WorkbenchService.compute_p2_sop_step(st, floor=0)
    assert step == 6
    assert done is True
    c, wb = _build()
    c.store.close()


def test_compute_sop_visual_interrupt_select_topic(fresh_env):
    from sandbox.models import PipelineType, SandboxTask
    from sandbox.workbench import WorkbenchService
    task = SandboxTask(pipeline=PipelineType.SOCIAL_MARKETING, batch_id="b", subject="x")
    task.result = {"thread_id": "1_abc"}
    st = {
        "values": {"generated_topics": []},
        "interrupt_info": {"action_required": "select_topic", "options": ["a", "b"]},
        "node_metrics": [],
    }
    vis = WorkbenchService.compute_sop_visual(st, task)
    assert vis["completed"] == [1]
    assert vis["active"] == 2
    c, wb = _build()
    c.store.close()


def test_compute_sop_visual_interrupt_review(fresh_env):
    from sandbox.models import PipelineType, SandboxTask
    from sandbox.workbench import WorkbenchService
    task = SandboxTask(pipeline=PipelineType.SOCIAL_MARKETING, batch_id="b", subject="x")
    task.result = {"thread_id": "1_abc"}
    st = {
        "values": {"generated_topics": [], "article_content": ""},
        "next_nodes": ["human_review"],
        "interrupt_info": {
            "action_required": "review",
            "article_preview": "draft text",
            "options": ["approve", "reject"],
        },
        "node_metrics": [],
    }
    vis = WorkbenchService.compute_sop_visual(st, task)
    assert vis["completed"] == [1, 2, 3]
    assert vis["active"] == 4
    c, wb = _build()
    c.store.close()


def test_submit_assets_requires_p2_done(fresh_env):
    from sandbox.models import ActionRequest
    c, wb = _build()

    async def work():
        r = await wb.run_action("emp_social", "social_agent", "fetch_trend",
                                ActionRequest(subject="闸口测试"))
        tid = r["task_id"]
        c.tasks[tid].result["thread_id"] = "fake"
        c.tasks[tid].result["p2_agent_done"] = False
        with pytest.raises(PermissionError):
            await wb.run_action("emp_social", "social_agent", "submit_assets",
                                ActionRequest(task_id=tid))
    run(work())
    c.store.close()


# ---------- 持久化往返 ----------
def test_persistence_roundtrip(fresh_env):
    from sandbox.models import ActionRequest
    c, wb = _build()

    async def work():
        r = await wb.run_action("emp_social", "social_agent", "fetch_trend",
                                ActionRequest(subject="持久化测试"))
        return r["task_id"]
    tid = run(work())
    assert tid in c.tasks
    c.store.close()

    # 模拟重启：新实例从同库加载
    c2, wb2 = _build()
    assert tid in c2.tasks, "任务应从 SQLite 恢复"
    assert len(wb2.tokens) >= 1, "token 流水应从 SQLite 恢复"
    c2.store.close()


# ---------- 日期过滤 ----------
def test_stats_date_filter(fresh_env):
    from sandbox.models import ActionRequest
    c, wb = _build()
    run(wb.run_action("emp_social", "social_agent", "fetch_trend",
                      ActionRequest(subject="日期测试")))
    today = wb.stats_daily()["totals"]["total_tokens"]
    past = wb.stats_daily("2020-01-01")["totals"]["total_tokens"]
    assert today > 0, "今天应有 token"
    assert past == 0, "历史日期应为 0"
    c.store.close()


# ---------- 业务线隔离 ----------
def test_pipeline_isolation(fresh_env):
    c, wb = _build()
    # 自媒体员工不能访问切片线的 agent
    with pytest.raises(PermissionError):
        wb.agent_detail("emp_social", "clip_agent")
    c.store.close()


# ---------- 离线降级 ----------
def test_offline_fallback(fresh_env):
    from sandbox.models import ActionRequest
    c, wb = _build()

    async def work():
        # 项目2 指向离线端口 → fetch_trend 应降级 mock，不抛异常
        return await wb.run_action("emp_social", "social_agent", "fetch_trend",
                                   ActionRequest(subject="离线测试"))
    r = run(work())
    assert r["task_id"] is not None, "离线时仍应创建任务（降级不阻塞）"
    assert r["task"]["sop_step"] >= 1, "SOP 仍应步进"
    c.store.close()


# ---------- 项目2 同步（离线分支）----------
def test_sync_offline(fresh_env):
    from sandbox.models import ActionRequest
    c, wb = _build()

    async def work():
        r = await wb.run_action("emp_social", "social_agent", "fetch_trend",
                                ActionRequest(subject="同步测试"))
        tid = r["task_id"]
        # 注入 thread_id，模拟已发起项目2 工作流
        c.tasks[tid].result["thread_id"] = "fake-thread"
        return await wb.sync_task("emp_social", tid)
    res = run(work())
    assert res["synced"] is False
    assert res.get("reason")
    c.store.close()


# ---------- 调度决策：安全批准 / 敏感驳回 ----------
def test_decision_safe_and_sensitive(fresh_env):
    from sandbox.conductor import WorkflowConductor
    from sandbox.models import BatchSubmission, DecisionRequest, PipelineType, TaskStatus

    c = WorkflowConductor()

    async def work():
        # 提交含极限词的营销批次：触发合规挂起
        bid = await c.submit_batch(BatchSubmission(
            pipeline=PipelineType.SOCIAL_MARKETING,
            subjects=["普通商品", "极限词商品"],
            payload={"copy": "全场好物"},
        ))
        await c.wait_batch(bid)
        return bid
    bid = run(work())
    # 决策：批准安全 + 驳回敏感
    res = c.apply_decision(DecisionRequest(batch_id=bid, approve_safe=True, reject_sensitive=True))
    # 至少有处理结果，且状态落到终态
    for tid in c.batches[bid]:
        assert c.tasks[tid].status in (
            TaskStatus.COMPLETED, TaskStatus.APPROVED,
            TaskStatus.REJECTED, TaskStatus.FAILED,
        )
    c.store.close()
