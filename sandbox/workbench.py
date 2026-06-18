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
        # 全量 token 记账流水：启动时从持久层加载（改进建议 P1-1）
        self.tokens: list[TokenRecord] = list(conductor.store.load_tokens())
        self._ext_clients: dict[str, Project2Client] = {}   # agent_key → 外部客户端（懒建）

    def _record_token(self, rec: TokenRecord) -> None:
        """记一条 token 流水并 write-through 落库"""
        self.tokens.append(rec)
        self.c.store.save_token(rec)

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

    @staticmethod
    def _external_frontend_url(agent_key: str) -> str | None:
        """外部 agent 独立前端首页（点击卡片时新标签打开）"""
        cfg = external_endpoint(agent_key)
        if not cfg:
            return None
        url = cfg.get("frontend_url")
        return url.rstrip("/") if url else None

    def _agent_payload(self, agent, emp: Employee) -> dict:
        payload = {
            "key": agent.key, "name": agent.name, "project_no": agent.project_no,
            "type": agent.type.value, "icon": agent.icon, "summary": agent.summary,
            "actions": [act.model_dump() for act in agent.actions],
        }
        frontend = self._external_frontend_url(agent.key)
        if frontend:
            payload["external_frontend_url"] = frontend
        return payload

    # ---------- 本线 agent 列表 ----------
    def agents_of(self, employee_id: str) -> list[dict]:
        emp = self._require_employee(employee_id)
        return [self._agent_payload(a, emp) for a in agents_for_pipeline(emp.pipeline)]

    def agent_detail(self, employee_id: str, agent_key: str) -> dict:
        emp = self._require_employee(employee_id)
        agent = AGENTS.get(agent_key)
        if not agent:
            raise KeyError(f"agent 不存在: {agent_key}")
        # 隔离校验：核心 agent 必须属于本线；共享 agent 三线可用
        if agent.type == AgentType.CORE and agent.pipeline != emp.pipeline:
            raise PermissionError(f"无权访问其他业务线的 agent: {agent_key}")
        detail = self._agent_payload(agent, emp)
        detail["pipeline"] = emp.pipeline.value
        detail["sop"] = SOP_STEPS[emp.pipeline]
        return detail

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

    # 项目2 Graph 节点 → 小媒 SOP 步序（小媒SOP与运营Agent节点映射.md §4.1）
    _P2_NODE_TO_SOP: dict[str, int] = {
        "plan_topics": 1,
        "human_select_topic": 2,
        "topic_selection": 1,
        "write_draft": 3,
        "human_review": 4,
        "extract_visuals": 5,
        "generate_images": 6,
    }

    @staticmethod
    def _normalize_interrupt(info) -> dict:
        if not info:
            return {}
        if isinstance(info, list):
            return info[0] if info and isinstance(info[0], dict) else {}
        return info if isinstance(info, dict) else {}

    @classmethod
    def _metric_node_names(cls, node_metrics: list) -> set[str]:
        return {m.get("node_name") for m in node_metrics if m.get("node_name")}

    @classmethod
    def _effective_topics(cls, vals: dict, interrupt: dict, result: dict) -> list:
        """项目2 常把选题放在 interrupt.options 而非 values.generated_topics（与前端 App.vue 一致）。"""
        topics = vals.get("generated_topics") or result.get("generated_topics") or []
        if topics:
            return topics
        if interrupt.get("action_required") == "select_topic":
            return interrupt.get("options") or []
        return []

    @classmethod
    def _effective_article(cls, vals: dict, interrupt: dict, result: dict) -> str:
        article = vals.get("article_content") or result.get("copy") or ""
        if article:
            return article
        if interrupt.get("action_required") == "review":
            return interrupt.get("article_preview") or ""
        return ""

    @classmethod
    def compute_sop_visual(cls, st: dict | None, task: SandboxTask) -> dict:
        """按 Graph 状态计算每步完成情况（completed 列表 + 当前 active 步）。"""
        vals = dict((st or {}).get("values") or {})
        r = task.result
        if not vals.get("generated_topics") and r.get("generated_topics"):
            vals["generated_topics"] = r["generated_topics"]
        if not vals.get("selected_topic") and r.get("selected_topic"):
            vals["selected_topic"] = r["selected_topic"]
        if not vals.get("article_content") and r.get("copy"):
            vals["article_content"] = r["copy"]
        if not vals.get("visual_points") and r.get("visual_points"):
            vals["visual_points"] = r["visual_points"]
        if not vals.get("image_urls") and r.get("images"):
            vals["image_urls"] = r["images"]
        if not vals.get("review_status") and r.get("review_status"):
            vals["review_status"] = r["review_status"]
        if not vals.get("status") and r.get("p2_status"):
            vals["status"] = r["p2_status"]

        metrics = (st or {}).get("node_metrics") or vals.get("node_metrics") or []
        nodes = cls._metric_node_names(metrics)
        interrupt = cls._normalize_interrupt((st or {}).get("interrupt_info") if st else None)
        if not interrupt.get("action_required") and r.get("interrupt_action"):
            interrupt = {"action_required": r["interrupt_action"], "options": r.get("generated_topics") or []}
        action_req = interrupt.get("action_required")
        next_nodes = set((st or {}).get("next_nodes") or [])

        topics = cls._effective_topics(vals, interrupt, r)
        article = cls._effective_article(vals, interrupt, r)

        completed: set[int] = set()
        if (topics or "plan_topics" in nodes or (r.get("thread_id") and task.sop_step >= 1)
                or action_req in ("select_topic", "review")):
            completed.add(1)
        if (vals.get("selected_topic") or vals.get("status") == "topic_selected"
                or action_req == "review" or article or "write_draft" in nodes):
            completed.add(2)
        if article or "write_draft" in nodes:
            completed.add(3)
        if vals.get("review_status") == "approved" or "human_review" in nodes:
            completed.add(4)
        if "extract_visuals" in nodes or vals.get("visual_points"):
            completed.add(5)

        images = vals.get("image_urls") or []
        p2_done = bool((st or {}).get("is_completed") and images) or bool(r.get("p2_agent_done"))
        if images or "generate_images" in nodes or p2_done:
            completed.add(6)

        if task.sop_step >= 7 and task.status == TaskStatus.SUSPENDED:
            completed.add(7)
        if task.status in (TaskStatus.COMPLETED, TaskStatus.APPROVED):
            completed.update(range(1, 8))

        active = 1
        for i in range(1, 8):
            if i not in completed:
                active = i
                break
        else:
            active = 7

        if action_req == "select_topic":
            completed.discard(2)
            active = 2
        elif action_req == "review":
            completed.discard(4)
            active = 4
        elif not action_req:
            running = {
                "topic_selection": 2, "write_draft": 3, "human_review": 4,
                "extract_visuals": 5, "generate_images": 6,
            }
            for nn in next_nodes:
                if nn in running:
                    active = running[nn]
                    completed.discard(active)
                    break

        max_step = max(completed) if completed else 0
        if active not in completed and active > 1:
            max_step = max(max_step, active - 1)

        return {
            "completed": sorted(completed),
            "active": active,
            "max_step": max_step,
            "p2_agent_done": p2_done,
        }

    @classmethod
    def compute_p2_sop_step(cls, st: dict, floor: int = 0) -> tuple[int, bool]:
        """按 state 推算最大 SOP 步序（单调不回退）。"""
        stub = SandboxTask(pipeline=PipelineType.SOCIAL_MARKETING, batch_id="stub", subject="stub")
        stub.sop_step = floor
        stub.result = {}
        vis = cls.compute_sop_visual(st, stub)
        step = max(floor, vis["max_step"])
        if vis["active"] not in vis["completed"]:
            step = max(step, vis["active"] - 1)
        return step, vis["p2_agent_done"]

    def _apply_p2_state(self, task: SandboxTask, st: dict) -> None:
        """把项目2 state 回写到 task.result，并推进 sop_step（不低于当前值）。"""
        vals = st.get("values") or {}
        interrupt = self._normalize_interrupt(st.get("interrupt_info"))

        if vals.get("generated_topics"):
            task.result["generated_topics"] = vals["generated_topics"]
        elif interrupt.get("action_required") == "select_topic" and interrupt.get("options"):
            task.result["generated_topics"] = interrupt["options"]
        if vals.get("selected_topic"):
            task.result["selected_topic"] = vals["selected_topic"]
        if vals.get("article_content"):
            task.result["copy"] = vals["article_content"]
        elif interrupt.get("action_required") == "review" and interrupt.get("article_preview"):
            task.result["copy"] = interrupt["article_preview"]
        if vals.get("image_urls"):
            task.result["images"] = vals["image_urls"]
        if vals.get("visual_points"):
            task.result["visual_points"] = vals["visual_points"]
        if vals.get("revision_count") is not None:
            task.result["revision_count"] = vals["revision_count"]

        task.result["p2_status"] = vals.get("status") or st.get("status")
        task.result["interrupt_action"] = interrupt.get("action_required")

        vis = self.compute_sop_visual(st, task)
        task.result["sop_completed"] = vis["completed"]
        task.result["sop_active"] = vis["active"]
        task.result["p2_agent_done"] = vis["p2_agent_done"]
        new_step = vis["max_step"]
        if vis["active"] not in vis["completed"]:
            new_step = max(new_step, vis["active"] - 1)
        task.sop_step = max(task.sop_step, new_step)

    def _sync_p2_tokens(self, employee_id: str, task: SandboxTask, st: dict) -> int:
        """补记项目2 node_metrics 的真实 token 增量，返回本次 delta。"""
        real_total = Project2Client.sum_tokens(st.get("node_metrics", []))
        already = sum(r.total for r in self.tokens
                      if r.task_id == task.id and r.agent == "social_agent" and r.action == "p2_sync")
        delta = real_total - already
        if delta > 0:
            self._record_token(TokenRecord(
                employee=employee_id, pipeline=task.pipeline, agent="social_agent",
                action="p2_sync", task_id=task.id, token_in=0, token_out=delta))
            task.token_total += delta
        return max(delta, 0)

    async def _pull_p2_state(self, employee_id: str, task: SandboxTask) -> dict:
        """拉取并应用项目2 state（sync_task 与 run_action 共用）。"""
        ext = self._ext_client("social_agent")
        if ext is None:
            raise Project2Error("social_agent 未配置外部端点")
        thread_id = task.result.get("thread_id")
        if not thread_id:
            raise Project2Error("该任务尚未发起项目2 工作流")
        st = await ext.get_state(thread_id)
        self._apply_p2_state(task, st)
        delta = self._sync_p2_tokens(employee_id, task, st)
        if task.status not in (TaskStatus.SUSPENDED, TaskStatus.COMPLETED, TaskStatus.APPROVED):
            task.status = TaskStatus.RUNNING
        task.log("项目2同步", f"状态 {task.result.get('p2_status')}，SOP→{task.sop_step}，token+{delta}")
        self.c.persist(task)
        return st

    async def sync_task(self, employee_id: str, task_id: str) -> dict:
        """拉取项目2 工作流 state，回写沙箱任务（小媒 SOP 透传闭环）。"""
        emp = self._require_employee(employee_id)
        task = self.c.tasks.get(task_id)
        if not task:
            raise KeyError(f"任务不存在: {task_id}")
        if task.pipeline != emp.pipeline or task.owner_employee not in (None, employee_id):
            raise PermissionError("无权同步其他业务线/他人的任务")

        if not task.result.get("thread_id"):
            return {"synced": False, "reason": "该任务尚未发起项目2 工作流",
                    "task": self._task_view(task, SOP_STEPS[emp.pipeline])}

        try:
            st = await self._pull_p2_state(employee_id, task)
        except Project2Offline:
            return {"synced": False, "reason": "项目2 离线",
                    "task": self._task_view(task, SOP_STEPS[emp.pipeline])}
        except Project2Error as e:
            return {"synced": False, "reason": str(e),
                    "task": self._task_view(task, SOP_STEPS[emp.pipeline])}

        return {
            "synced": True,
            "p2_status": task.result.get("p2_status"),
            "p2_agent_done": task.result.get("p2_agent_done", False),
            "task": self._task_view(task, SOP_STEPS[emp.pipeline]),
        }

    def _task_view(self, t: SandboxTask, steps: list[str]) -> dict:
        total = len(steps)
        completed_list = t.result.get("sop_completed") or []
        if completed_list and t.result.get("thread_id"):
            pct = round(len(completed_list) / total * 100) if total else 0
        else:
            pct = round(min(t.sop_step, total) / total * 100) if total else 0
        if t.status in (TaskStatus.COMPLETED, TaskStatus.APPROVED):
            cur = "已全部完成"
        elif 1 <= t.sop_step <= total:
            cur = steps[t.sop_step - 1]
        else:
            cur = "未开始"

        view: dict = {
            "task_id": t.id, "subject": t.subject, "status": t.status.value,
            "risk": t.risk.value, "sop_step": t.sop_step, "sop_total": total,
            "sop_current": cur, "progress": pct, "token_total": t.token_total,
            "alert": t.alert_message, "note": t.result.get("note"),
            "updated_at": t.updated_at.isoformat(),
            "has_thread_id": bool(t.result.get("thread_id")),
            "p2_agent_done": bool(t.result.get("p2_agent_done")),
            "revision_count": t.result.get("revision_count", 0),
            "sop_completed": t.result.get("sop_completed", []),
            "sop_active": t.result.get("sop_active", 0),
        }
        if t.pipeline == PipelineType.SOCIAL_MARKETING and t.result.get("p2_agent_done"):
            copy = t.result.get("copy") or ""
            images = t.result.get("images") or []
            view["preview"] = {
                "topic": t.result.get("selected_topic") or t.subject,
                "copy_snippet": (copy[:80] + "…") if len(copy) > 80 else copy,
                "image_count": len(images),
            }
        return view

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

        ext = self._ext_client(agent_key)

        # 关联或新建任务（共享 agent 的查询类动作可无任务）
        task = None
        if req.task_id:
            task = self.c.tasks.get(req.task_id)
            if task and task.pipeline != emp.pipeline:
                raise PermissionError("无权操作其他业务线的任务")
        if task is None and agent.type == AgentType.CORE:
            task = self._new_task(emp, req.subject or f"{emp.pipeline.label}-{uuid.uuid4().hex[:4]}")

        if (action_key == "submit_assets" and agent_key == "social_agent"
                and ext is not None and task is not None
                and not task.result.get("p2_agent_done")):
            raise PermissionError("请先在项目2 完成配图生成，再点「同步项目2 进度」后提交闸口")

        # 产物：优先走真实外部 agent（项目2），失败/离线降级 mock
        real_tokens = None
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
        self._record_token(rec)

        # SOP 步进 + 任务累计
        if task is not None:
            if action.sop_step:
                task.sop_step = max(task.sop_step, action.sop_step)
                task.status = TaskStatus.RUNNING
            task.token_total += rec.total
            task.log(f"{agent.name}·{action.label}", output.get("summary", ""))
            task.result.update(output.get("result", {}))
            # 项目2 真实链路：有 thread_id 时拉 state 对齐 SOP
            if ext is not None and agent_key == "social_agent" and task.result.get("thread_id"):
                try:
                    await self._pull_p2_state(employee_id, task)
                except (Project2Offline, Project2Error):
                    pass  # 离线/错误不阻塞动作回显
            # 提交类动作 → 跑到闸口，按敏感判定挂起
            if action_key in ("submit_assets", "submit_dataset"):
                self._gate(task, agent_key)
            self.c.persist(task)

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
                    "result": {
                        "topics": topics,
                        "generated_topics": topics,
                        "thread_id": res.get("thread_id"),
                    },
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
                        "selected_topic": vals.get("selected_topic", ""),
                        "visual_points": vals.get("visual_points", []),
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
        if batch_id not in self.c.batches:
            self.c.batches[batch_id] = []
            self.c.batch_meta[batch_id] = {"pipeline": emp.pipeline, "ts": datetime.now()}
            self.c.store.save_batch(batch_id, emp.pipeline.value, datetime.now().isoformat())
        t = SandboxTask(pipeline=emp.pipeline, batch_id=batch_id, subject=subject,
                        owner_employee=emp.id)
        self.c.tasks[t.id] = t
        self.c.batches[batch_id].append(t.id)
        self.c.persist(t)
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
            task.sop_step = max(task.sop_step, 7)
            task.risk = task.risk  # 保持 SAFE
            task.status = TaskStatus.SUSPENDED
            task.result["note"] = "Agent 产出已完成，等待老板放行分发"

    def _mock_output(self, agent_key: str, action_key: str, task, params: dict) -> dict:
        """占位 mock 产物（留出真实 agent 接入口）"""
        subj = task.subject if task else params.get("subject", "")
        K = f"{agent_key}.{action_key}"
        if K == "social_agent.fetch_trend":
            return {"summary": f"（mock）已生成 {subj} 相关选题候选",
                    "result": {"generated_topics": [f"{subj}选题{i}" for i in range(1, 4)]}}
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
        today = datetime.now().date()
        # 仅统计当天的 token 流水（改进建议 P1-2：此前未按日期过滤）
        recs = [r for r in self.tokens
                if r.employee == employee_id and r.ts.date() == today]
        done = [t for t in self.c.tasks.values()
                if t.owner_employee == employee_id and t.status in
                (TaskStatus.APPROVED, TaskStatus.COMPLETED)
                and t.updated_at.date() == today]
        by_agent: dict[str, dict] = {}
        for r in recs:
            a = by_agent.setdefault(r.agent, {"calls": 0, "tokens": 0})
            a["calls"] += 1
            a["tokens"] += r.total
        return {
            "date": today.strftime("%Y-%m-%d"),
            "employee": emp.name, "employee_id": emp.id,
            "pipeline": emp.pipeline.value if emp.pipeline else None,
            "completed_tasks": len(done),
            "total_calls": len(recs),
            "total_tokens": sum(r.total for r in recs),
            "by_agent": {AGENTS[k].name if k in AGENTS else k: v for k, v in by_agent.items()},
        }

    def stats_daily(self, date: str | None = None) -> dict:
        """全员日终统计 (老板视角)。date 形如 YYYY-MM-DD，默认今天（改进建议 P1-2）"""
        from datetime import date as _date
        target = _date.fromisoformat(date) if date else datetime.now().date()

        by_emp: dict[str, dict] = {}
        by_pipeline: dict[str, dict] = {}
        by_agent: dict[str, dict] = {}
        day_recs = [r for r in self.tokens if r.ts.date() == target]
        for r in day_recs:
            ename = EMPLOYEES[r.employee].name if r.employee in EMPLOYEES else r.employee
            e = by_emp.setdefault(r.employee, {"name": ename, "calls": 0, "tokens": 0})
            e["calls"] += 1; e["tokens"] += r.total
            p = by_pipeline.setdefault(r.pipeline.value, {"label": r.pipeline.label, "calls": 0, "tokens": 0})
            p["calls"] += 1; p["tokens"] += r.total
            aname = AGENTS[r.agent].name if r.agent in AGENTS else r.agent
            a = by_agent.setdefault(r.agent, {"name": aname, "calls": 0, "tokens": 0})
            a["calls"] += 1; a["tokens"] += r.total

        # 任务计数按当天 updated_at 过滤
        tasks = [t for t in self.c.tasks.values() if t.updated_at.date() == target]
        done = [t for t in tasks if t.status in (TaskStatus.APPROVED, TaskStatus.COMPLETED)]
        suspended = [t for t in tasks if t.status == TaskStatus.SUSPENDED]
        rejected = [t for t in tasks if t.status == TaskStatus.REJECTED]
        return {
            "date": target.strftime("%Y-%m-%d"),
            "totals": {
                "completed_tasks": len(done),
                "suspended_tasks": len(suspended),
                "rejected_tasks": len(rejected),
                "total_calls": len(day_recs),
                "total_tokens": sum(r.total for r in day_recs),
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
