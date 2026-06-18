# FastAPI 应用入口 — Workbuddy 智能沙箱调度引擎 REST API (架构 §7)
"""
启动: uvicorn sandbox.app:app --reload
文档: http://127.0.0.1:8000/docs
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .conductor import WorkflowConductor
from .dashboard import DashboardService
from .models import ActionRequest, BatchSubmission, DecisionRequest, LoginRequest
from .workbench import WorkbenchService

STATIC_DIR = Path(__file__).parent / "static"

conductor = WorkflowConductor()
dashboard = DashboardService(conductor)
workbench = WorkbenchService(conductor)


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("Workbuddy 智能沙箱调度引擎已上线。")
    print("已将 8 个项目解耦并归流至【自媒体营销】【直播切片】【语音考核】3 条纵向高并发流水线，底层 MCP 总线已就绪。")
    print(f"持久化：SQLite @ {conductor.store.path}（已加载 {len(conductor.tasks)} 个任务 / {len(workbench.tokens)} 条 token 流水）")
    yield
    conductor.store.close()


app = FastAPI(title="Workbuddy 智能沙箱调度引擎", version="3.3", lifespan=lifespan)


@app.get("/", summary="批处理决策看板 (前端)")
async def root():
    index = STATIC_DIR / "index.html"
    if index.exists():
        return FileResponse(index)
    return {"engine": "Workbuddy 智能沙箱调度引擎", "message": "前端未找到，请访问 /docs 使用 API"}


@app.get("/api", summary="启动元指令 (JSON)")
async def api_meta():
    return {
        "engine": "Workbuddy 智能沙箱调度引擎",
        "version": "2.0",
        "message": "已将 8 个项目解耦并归流至【自媒体营销】【直播切片】【语音考核】3 条纵向高并发流水线，底层 MCP 总线已就绪。请下达您的批量任务指令。",
        "pipelines": ["Pipeline_Social_Marketing", "Pipeline_Live_Clipping", "Pipeline_Voice_Audit"],
    }


@app.get("/briefing", summary="沙箱运行简报（基础设施健康）")
async def briefing():
    return await dashboard.briefing()


@app.post("/batches", summary="下达批量任务指令（多线程隔离并发执行）")
async def submit_batch(sub: BatchSubmission):
    batch_id = await conductor.submit_batch(sub)
    return {"batch_id": batch_id, "subjects": len(sub.subjects), "pipeline": sub.pipeline.value}


@app.get("/board", summary="批处理集中决策看板（概览 + 全部待决批次）")
async def board():
    return dashboard.full_board()


@app.get("/board/overview", summary="运行中流水线并发概览")
async def board_overview():
    return dashboard.overview()


@app.get("/batches/{batch_id}", summary="单批次决策看板")
async def batch_board(batch_id: str, wait: bool = False):
    if wait:
        await conductor.wait_batch(batch_id)
    try:
        return dashboard.batch_board(batch_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.get("/batches/{batch_id}/text", response_class=PlainTextResponse, summary="文字版批处理看板")
async def batch_board_text(batch_id: str, wait: bool = False):
    if wait:
        await conductor.wait_batch(batch_id)
    try:
        return dashboard.render_text(batch_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/decisions", summary="人类批处理决策（一键批准 / 驳回熔断）")
async def apply_decision(req: DecisionRequest):
    try:
        return conductor.apply_decision(req)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


# ============================================================
# v3.0 多角色工作台接口 (REQUIREMENTS §9)
# ============================================================

def _wrap(fn):
    """统一把 KeyError→404 / PermissionError→403"""
    try:
        return fn()
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


async def _awrap(coro):
    """异步版：统一把 KeyError→404 / PermissionError→403"""
    try:
        return await coro
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


@app.get("/workbench", summary="员工工作台 (前端)")
async def workbench_page():
    page = STATIC_DIR / "workbench.html"
    if page.exists():
        return FileResponse(page)
    raise HTTPException(status_code=404, detail="workbench.html 未找到")


@app.post("/login", summary="mock 登录，返回角色与绑定业务线")
async def login(req: LoginRequest):
    return _wrap(lambda: workbench.login(req.employee_id).model_dump())


@app.get("/me/agents", summary="列出本业务线可操作的 agent")
async def my_agents(employee_id: str):
    return _wrap(lambda: workbench.agents_of(employee_id))


@app.get("/agents/{agent_key}", summary="进入某 agent 操作台")
async def agent_detail(agent_key: str, employee_id: str):
    return _wrap(lambda: workbench.agent_detail(employee_id, agent_key))


@app.post("/agents/{agent_key}/actions/{action_key}", summary="执行 agent 内部动作")
async def run_action(agent_key: str, action_key: str, employee_id: str, req: ActionRequest):
    return await _awrap(workbench.run_action(employee_id, agent_key, action_key, req))


@app.get("/me/tasks", summary="本业务线任务列表 + SOP 进度")
async def my_tasks(employee_id: str):
    return _wrap(lambda: workbench.my_tasks(employee_id))


@app.post("/me/tasks/{task_id}/sync", summary="同步项目2 工作流进度回沙箱任务（透传闭环）")
async def sync_task(task_id: str, employee_id: str):
    return await _awrap(workbench.sync_task(employee_id, task_id))


@app.get("/me/sop", summary="本业务线 SOP 步骤定义")
async def my_sop(employee_id: str):
    return _wrap(lambda: workbench.my_sop(employee_id))


@app.get("/me/stats/today", summary="个人当日工作量 + token")
async def my_stats(employee_id: str):
    return _wrap(lambda: workbench.stats_today(employee_id))


@app.get("/board/staff", summary="员工在岗视图 (老板)")
async def board_staff():
    return workbench.staff_view()


@app.get("/stats/daily", summary="全员日终统计 (老板)")
async def stats_daily(date: str | None = None):
    return _wrap(lambda: workbench.stats_daily(date))


# 静态资源挂载（前端看板的 css/js 等，若有）
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
