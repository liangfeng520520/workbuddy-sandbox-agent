# 多角色工作台服务 (Workbench Service — REQUIREMENTS §2/§4/§7)
"""
在调度大脑之上的"员工干活"层：
  - 员工账号与业务线隔离
  - agent 操作台动作执行（占位 mock 产物 + token 记账 + SOP 步进）
  - 个人/全员日终统计
"""
from __future__ import annotations

import random
import uuid
from datetime import datetime

from .agents import AGENTS, SOP_STEPS, agents_for_pipeline, external_endpoint, get_action
from .clients.project2_client import Project2Client, Project2Error, Project2Offline
from .conductor import WorkflowConductor
from .models import (
    ActionRequest,
    AgentType,
    Employee,
    PipelineType,
    Role,
    SandboxTask,
    SensitiveReason,
    TaskStatus,
    TokenRecord,
)

# ---------- mock 员工账号 (REQUIREMENTS §2.3) ----------
EMPLOYEES: dict[str, Employee] = {
    "emp_social": Employee(id="emp_social", name="小媒 · 自媒体运营", role=Role.EMPLOYEE,
                           pipeline=PipelineType.SOCIAL_MARKETING),
    "emp_live": Employee(id="emp_live", name="小切 · 直播切片师", role=Role.EMPLOYEE,
                         pipeline=PipelineType.LIVE_CLIPPING),
    "emp_voice": Employee(id="emp_voice", name="小呼 · 语音质检员", role=Role.EMPLOYEE,
                          pipeline=PipelineType.VOICE_AUDIT),
    "boss": Employee(id="boss", name="老板 · 全局视角", role=Role.BOSS, pipeline=None),
}

BANNED_WORDS = ["最", "第一", "国家级", "顶级", "绝对", "永久"]


class WorkbenchService:
    def __init__(self, conductor: WorkflowConductor) -> None:
        self.c = conductor
        self.tokens: list[TokenRecord] = []          # 全量 token 记账流水
        self._ext_clients: dict[str, Project2Client] = {}   # agent_key → 外部客户端（懒建）

    def _ext_client(self, agent_key: str) -> Project2Client | None:
        """按 EXTERNAL_ENDPOINTS 懒建外部 agent 客户端"""
        cfg = external_endpoint(agent_key)
        if not cfg or cfg.get("kind") != "rest_langgraph":
            return None
        if agent_key not in self._ext_clients:
            auth = cfg.get("auth", {})
            self._ext_clients[agent_key] = Project2Client(
                base_url=cfg["base_url"], api_prefix=cfg["api_prefix"],
                frontend_url=cfg["frontend_url"],
                username=auth.get("username", "sandbox"),
                password=auth.get("password", "sandbox123"),
            )
        return self._ext_clients[agent_key]

    # ---------- 登录 ----------
    def login(self, employee_id: str) -> Employee:
        emp = EMPLOYEES.get(employee_id)
        if not emp:
            raise KeyError(f"账号不存在: {employee_id}")
        return emp

    def _require_employee(self, employee_id: str) -> Employee:
        emp = self.login(employee_id)
        if emp.role != Role.EMPLOYEE or emp.pipeline is None:
            raise PermissionError("仅员工可操作业务线 agent")
        return emp

    # ---------- 本线 agent 列表 ----------
    def agents_of(self, employee_id: str) -> list[dict]:
        emp = self._require_employee(employee_id)
        out = []
        for a in agents_for_pipeline(emp.pipeline):
            out.append({
                "key": a.key, "name": a.name, "project_no": a.project_no,
                "type": a.type.value, "icon": a.icon, "summary": a.summary,
                "actions": [act.model_dump() for act in a.actions],
            })
        return out

    def agent_detail(self, employee_id: str, agent_key: str) -> dict:
        emp = self._require_employee(employee_id)
        agent = AGENTS.get(agent_key)
        if not agent:
            raise KeyError(f"agent 不存在: {agent_key}")
        # 隔离校验：核心 agent 必须属于本线；共享 agent 三线可用
        if agent.type == AgentType.CORE and agent.pipeline != emp.pipeline:
            raise PermissionError(f"无权访问其他业务线的 agent: {agent_key}")
        return {
            "key": agent.key, "name": agent.name, "project_no": agent.project_no,
            "type": agent.type.value, "icon": agent.icon, "summary": agent.summary,
            "actions": [act.model_dump() for act in agent.actions],
            "pipeline": emp.pipeline.value, "sop": SOP_STEPS[emp.pipeline],
        }

    # ---------- 本线任务（隔离）----------
    def my_tasks(self, employee_id: str) -> list[dict]:
        emp = self._require_employee(employee_id)
        steps = SOP_STEPS[emp.pipeline]
        out = []
        for t in self.c.tasks.values():
            if t.pipeline != emp.pipeline:
                continue
            if t.owner_employee not in (None, employee_id):
                continue
            out.append(self._task_view(t, steps))
        out.sort(key=lambda x: x["updated_at"], reverse=True)
        return out

    def _task_view(self, t: SandboxTask, steps: list[str]) -> dict:
        total = len(steps)
        pct = round(min(t.sop_step, total) / total * 100) if total else 0
        cur = steps[t.sop_step - 1] if 1 <= t.sop_step <= total else ("未开始" if t.sop_step == 0 else "完成")
        return {
            "task_id": t.id, "subject": t.subject, "status": t.status.value,
            "risk": t.risk.value, "sop_step": t.sop_step, "sop_total": total,
            "sop_current": cur, "progress": pct, "token_total": t.token_total,
            "alert": t.alert_message, "note": t.result.get("note"),
            "updated_at": t.updated_at.isoformat(),
        }

    def my_sop(self, employee_id: str) -> dict:
        emp = self._require_employee(employee_id)
        return {"pipeline": emp.pipeline.value, "label": emp.pipeline.label, "steps": SOP_STEPS[emp.pipeline]}

    # ---------- 执行 agent 动作（核心）----------
    async def run_action(self, employee_id: str, agent_key: str, action_key: str, req: ActionRequest) -> dict:
        emp = self._require_employee(employee_id)
        agent = AGENTS.get(agent_key)
        if not agent:
            raise KeyError(f"agent 不存在: {agent_key}")
        if agent.type == AgentType.CORE and agent.pipeline != emp.pipeline:
            raise PermissionError("无权操作其他业务线的 agent")
        action = get_action(agent_key, action_key)
        if not action:
            raise KeyError(f"动作不存在: {agent_key}.{action_key}")

        # 关联或新建任务（共享 agent 的查询类动作可无任务）
        task = None
        if req.task_id:
            task = self.c.tasks.get(req.task_id)
            if task and task.pipeline != emp.pipeline:
                raise PermissionError("无权操作其他业务线的任务")
        if task is None and agent.type == AgentType.CORE:
            task = self._new_task(emp, req.subject or f"{emp.pipeline.label}-{uuid.uuid4().hex[:4]}")

        # 产物：优先走真实外部 agent（项目2），失败/离线降级 mock
        real_tokens = None
        ext = self._ext_client(agent_key)
        if ext is not None:
            output, real_tokens = await self._call_project2(ext, agent_key, action_key, task, req.params)
        else:
            output = self._mock_output(agent_key, action_key, task, req.params)

        # token 记账：真实值（项目2 node_metrics）优先,否则用估算
        if real_tokens is not None:
            rec = TokenRecord(employee=employee_id, pipeline=emp.pipeline, agent=agent_key,
                              action=action_key, task_id=task.id if task else None,
                              token_in=0, token_out=real_tokens)
        else:
            rec = TokenRecord(employee=employee_id, pipeline=emp.pipeline, agent=agent_key,
                              action=action_key, task_id=task.id if task else None,
                              token_in=action.token_in, token_out=action.token_out)
        self.tokens.append(rec)

        # SOP 步进 + 任务累计
        if task is not None:
            if action.sop_step:
                task.sop_step = max(task.sop_step, action.sop_step)
                task.status = TaskStatus.RUNNING
            task.token_total += rec.total
            task.log(f"{agent.name}·{action.label}", output.get("summary", ""))
            task.result.update(output.get("result", {}))
            # 提交类动作 → 跑到闸口，按敏感判定挂起
            if action_key in ("submit_assets", "submit_dataset"):
                self._gate(task, agent_key)

        return {
            "agent": agent_key, "action": action_key,
            "task_id": task.id if task else None,
            "output": output, "token": rec.total,
            "task": self._task_view(task, SOP_STEPS[emp.pipeline]) if task else None,
        }

    async def _call_project2(self, ext: Project2Client, agent_key: str, action_key: str,
                             task, params: dict) -> tuple[dict, int | None]:
        """调用项目2 真实 agent；离线/失败时降级 mock。返回 (output, real_tokens|None)"""
        cfg = external_endpoint(agent_key)
        amap = cfg.get("action_map", {}).get(action_key, {})
        call = amap.get("call")
        subj = task.subject if task else params.get("subject", "")
        try:
            if call == "start":
                res = await ext.start(subj)
                if task is not None and res.get("thread_id"):
                    task.result["thread_id"] = res["thread_id"]
                tok = Project2Client.sum_tokens(res.get("node_metrics", []))
                topics = res.get("topics", [])
                return ({
                    "summary": f"项目2 已生成 {len(topics)} 个选题（thread {res.get('thread_id','')[:8]}）",
                    "result": {"topics": topics, "thread_id": res.get("thread_id")},
                    "preview": {"type": "list", "content": topics or ["（无选题返回）"]},
                }, tok or None)

            if call == "passthrough":
                thread_id = task.result.get("thread_id") if task else None
                url = ext.frontend_url(thread_id)
                step = amap.get("to", "")
                label = "选择选题并生成文章" if step == "select_topic" else "审核文章（通过/驳回）"
                return ({
                    "summary": f"需在项目2 前端完成「{label}」",
                    "result": {},
                    "preview": {"type": "redirect", "url": url, "label": label},
                }, None)

            if call == "collect":
                thread_id = task.result.get("thread_id") if task else None
                if not thread_id:
                    return ({"summary": "尚未发起项目2 工作流,无法回收", "result": {}}, None)
                st = await ext.get_state(thread_id)
                vals = st.get("values", {})
                tok = Project2Client.sum_tokens(st.get("node_metrics", []))
                return ({
                    "summary": f"回收项目2 产物（状态 {st.get('status')}）",
                    "result": {
                        "copy": vals.get("article_content", ""),
                        "images": vals.get("image_urls", []),
                        "status": st.get("status"),
                    },
                    "preview": {"type": "text",
                                "content": (vals.get("article_content") or "（文章未完成）")[:200]},
                }, tok or None)

        except Project2Offline:
            out = self._mock_output(agent_key, action_key, task, params)
            out["summary"] = "⚠️ 项目2 离线,降级为 mock：" + out.get("summary", "")
            out["offline"] = True
            return (out, None)
        except Project2Error as e:
            out = self._mock_output(agent_key, action_key, task, params)
            out["summary"] = f"⚠️ 项目2 返回错误,降级 mock：{e}"
            return (out, None)

        # 未映射的动作 → mock
        return (self._mock_output(agent_key, action_key, task, params), None)


    def _new_task(self, emp: Employee, subject: str) -> SandboxTask:
        batch_id = f"WB-{emp.id}-{datetime.now():%Y%m%d}"
        self.c.batches.setdefault(batch_id, [])
        self.c.batch_meta.setdefault(batch_id, {"pipeline": emp.pipeline, "ts": datetime.now()})
        t = SandboxTask(pipeline=emp.pipeline, batch_id=batch_id, subject=subject,
                        owner_employee=emp.id)
        self.c.tasks[t.id] = t
        self.c.batches[batch_id].append(t.id)
        return t

    def _gate(self, task: SandboxTask, agent_key: str) -> None:
        """提交到闸口：按业务线判定敏感节点并挂起，交老板决策"""
        copy = task.result.get("copy", "")
        hit = next((w for w in BANNED_WORDS if w in copy), None)
        if hit:
            task.flag_sensitive(SensitiveReason.COMPLIANCE,
                                f'文案含极限词 "{hit}"，需人工微调', "[点击微调文案]")
        elif task.pipeline == PipelineType.VOICE_AUDIT:
            task.flag_sensitive(SensitiveReason.COMPLIANCE,
                                "样本待汇入微调引擎，需确认是否进化模型", "[确认进化]")
        else:
            # 批量群发上线属敏感闸口，但合规通过 → 落安全区等老板一键放行
            task.risk = task.risk  # 保持 SAFE
            task.status = TaskStatus.SUSPENDED
            task.result["note"] = "前置处理完成，等待老板放行分发"

    def _mock_output(self, agent_key: str, action_key: str, task, params: dict) -> dict:
        """占位 mock 产物（留出真实 agent 接入口）"""
        subj = task.subject if task else params.get("subject", "")
        K = f"{agent_key}.{action_key}"
        if K == "social_agent.fetch_trend":
            return {"summary": f"提取 {subj} 趋势：热度上升，聊天记录 {random.randint(50,500)} 条",
                    "result": {"trend": "热度上升"}}
        if K == "social_agent.gen_copy":
            copy = params.get("copy") or f"{subj} 上新，品质之选，限时优惠"
            return {"summary": f"生成文案：{copy}", "result": {"copy": copy},
                    "preview": {"type": "text", "content": copy}}
        if K == "social_agent.gen_poster":
            return {"summary": f"生成海报 poster-{subj}", "result": {"poster": f"img://{subj}"},
                    "preview": {"type": "image", "content": f"海报[{subj}]"}}
        if K == "social_agent.gen_video":
            return {"summary": f"生成短视频 video-{subj}", "result": {"video": f"mp4://{subj}"},
                    "preview": {"type": "video", "content": f"短视频[{subj}] 0:15"}}
        if K == "social_agent.regen":
            return {"summary": "已按新 prompt 重新生成（token 叠加）",
                    "preview": {"type": "text", "content": "重生成版本 v2"}}
        if K == "clip_agent.fetch_record":
            if random.random() < 0.12:
                raise FileNotFoundError(f"主播 {subj} 录像缺失，无法切片")
            return {"summary": f"获取 {subj} 录像，时长 {random.randint(60,180)} 分钟",
                    "result": {"duration": random.randint(60, 180)}}
        if K == "clip_agent.pick_highlight":
            n = random.randint(4, 9)
            return {"summary": f"挑出 {n} 个高光段", "result": {"clips": n},
                    "preview": {"type": "list", "content": [f"高光#{i} 00:{i*7:02d}" for i in range(1, n+1)]}}
        if K == "clip_agent.adjust_timeline":
            return {"summary": "时间轴已微调", "preview": {"type": "text", "content": "切片起止点 +/-2s"}}
        if K == "clip_agent.add_subtitle":
            return {"summary": "字幕已生成并烧入", "preview": {"type": "text", "content": "字幕轨道 ✓"}}
        if K == "voice_agent.import_list":
            n = int(params.get("size", 5))
            return {"summary": f"导入名单 {n} 人", "result": {"list_size": n}}
        if K == "voice_agent.make_call":
            return {"summary": f"对 {subj} 完成外呼", "result": {"called": True}}
        if K == "voice_agent.transcribe":
            return {"summary": "通话转写完成，已入 RAG",
                    "preview": {"type": "text", "content": "客户：这个怎么卖？/ 坐席：现在下单立减…"}}
        if K == "audit_agent.score":
            sc = random.randint(55, 98)
            v = "优秀话术" if sc >= 85 else ("问题话术" if sc < 70 else "合格")
            return {"summary": f"质检打分 {sc}（{v}）", "result": {"score": sc, "verdict": v},
                    "preview": {"type": "kv", "content": {"开场": sc-5, "挖需": sc-2, "异议": sc-8, "促单": sc}}}
        if K == "audit_agent.annotate":
            v = task.result.get("verdict", "合格") if task else "合格"
            kind = "DPO" if v != "合格" else "SFT"
            return {"summary": f"标注完成，提取 {kind} 样本", "result": {"dataset_kind": kind}}
        if action_key in ("submit_assets", "submit_dataset"):
            return {"summary": "已提交，进入人审闸口", "result": {}}
        # 共享 agent 查询类
        if agent_key == "data_platform":
            return {"summary": "数据中台返回数据集预览",
                    "preview": {"type": "list", "content": ["聊天记录集", "客户名单集", "直播录像源"]}}
        if agent_key == "asset_center":
            return {"summary": "素材中心资产列表",
                    "preview": {"type": "list", "content": ["营销图 x128", "短视频 x46", "切片 x312"]}}
        if agent_key == "finetune_engine":
            return {"summary": "待汇入数据集：SFT 86 条 / DPO 23 条",
                    "preview": {"type": "kv", "content": {"SFT": 86, "DPO": 23}}}
        return {"summary": f"{K} 执行完成", "result": {}}

    # ---------- 统计 (REQUIREMENTS §7) ----------
    def stats_today(self, employee_id: str) -> dict:
        emp = self.login(employee_id)
        recs = [r for r in self.tokens if r.employee == employee_id]
        done = [t for t in self.c.tasks.values()
                if t.owner_employee == employee_id and t.status in
                (TaskStatus.APPROVED, TaskStatus.COMPLETED)]
        by_agent: dict[str, dict] = {}
        for r in recs:
            a = by_agent.setdefault(r.agent, {"calls": 0, "tokens": 0})
            a["calls"] += 1
            a["tokens"] += r.total
        return {
            "employee": emp.name, "employee_id": emp.id,
            "pipeline": emp.pipeline.value if emp.pipeline else None,
            "completed_tasks": len(done),
            "total_calls": len(recs),
            "total_tokens": sum(r.total for r in recs),
            "by_agent": {AGENTS[k].name if k in AGENTS else k: v for k, v in by_agent.items()},
        }

    def stats_daily(self) -> dict:
        """全员日终统计 (老板视角)"""
        by_emp: dict[str, dict] = {}
        by_pipeline: dict[str, dict] = {}
        by_agent: dict[str, dict] = {}
        for r in self.tokens:
            e = by_emp.setdefault(r.employee, {"name": EMPLOYEES[r.employee].name, "calls": 0, "tokens": 0})
            e["calls"] += 1; e["tokens"] += r.total
            p = by_pipeline.setdefault(r.pipeline.value, {"label": r.pipeline.label, "calls": 0, "tokens": 0})
            p["calls"] += 1; p["tokens"] += r.total
            a = by_agent.setdefault(r.agent, {"name": AGENTS[r.agent].name, "calls": 0, "tokens": 0})
            a["calls"] += 1; a["tokens"] += r.total

        tasks = list(self.c.tasks.values())
        done = [t for t in tasks if t.status in (TaskStatus.APPROVED, TaskStatus.COMPLETED)]
        suspended = [t for t in tasks if t.status == TaskStatus.SUSPENDED]
        rejected = [t for t in tasks if t.status == TaskStatus.REJECTED]
        return {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "totals": {
                "completed_tasks": len(done),
                "suspended_tasks": len(suspended),
                "rejected_tasks": len(rejected),
                "total_calls": len(self.tokens),
                "total_tokens": sum(r.total for r in self.tokens),
            },
            "by_employee": by_emp,
            "by_pipeline": by_pipeline,
            "by_agent": by_agent,
        }

    def staff_view(self) -> list[dict]:
        """员工在岗视图 (老板看板) — 每个员工正在哪条线、手头任务"""
        out = []
        for emp in EMPLOYEES.values():
            if emp.role != Role.EMPLOYEE:
                continue
            mine = [t for t in self.c.tasks.values() if t.owner_employee == emp.id]
            active = [t for t in mine if t.status in (TaskStatus.RUNNING, TaskStatus.SUSPENDED)]
            out.append({
                "employee": emp.name, "employee_id": emp.id,
                "pipeline": emp.pipeline.value, "label": emp.pipeline.label,
                "active_tasks": len(active), "total_tasks": len(mine),
                "tokens_today": sum(r.total for r in self.tokens if r.employee == emp.id),
            })
        return out
