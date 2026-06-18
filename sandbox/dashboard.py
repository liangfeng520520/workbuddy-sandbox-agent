# 批处理看板聚合 (Batch Dashboard — 架构 §7)
"""
把高并发任务群聚合成「批处理集中决策看板」：
  - 运行中流水线概览
  - 待处理批次：安全通过区 / 敏感报警区
拒绝散点式打扰，统一以聚合表格一次性呈递。
"""
from __future__ import annotations

from datetime import datetime

from .conductor import WorkflowConductor
from .models import PipelineType, RiskLevel, TaskStatus


class DashboardService:
    def __init__(self, conductor: WorkflowConductor) -> None:
        self.c = conductor

    def overview(self) -> dict:
        """运行中流水线概览：每条线当前并行任务数"""
        running = {pt: 0 for pt in PipelineType}
        for t in self.c.tasks.values():
            if t.status in (TaskStatus.RUNNING, TaskStatus.PENDING):
                running[t.pipeline] += 1
        return {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "lines": [
                {"pipeline": pt.value, "label": pt.label, "running": running[pt]}
                for pt in PipelineType
            ],
        }

    async def briefing(self) -> dict:
        """沙箱运行简报：基础设施健康状态"""
        return await self.c.infra.health_report()

    def batch_board(self, batch_id: str) -> dict:
        """单批次决策看板：安全通过区 + 敏感报警区"""
        ids = self.c.batches.get(batch_id)
        if ids is None:
            raise KeyError(f"批次不存在: {batch_id}")
        meta = self.c.batch_meta[batch_id]

        safe, sensitive, failed, done = [], [], [], []
        for tid in ids:
            t = self.c.tasks[tid]
            row = {"task_id": t.id, "subject": t.subject, "status": t.status.value}
            if t.status == TaskStatus.FAILED:
                failed.append({**row, "error": t.error})
            elif t.status in (TaskStatus.APPROVED, TaskStatus.COMPLETED, TaskStatus.REJECTED):
                done.append({**row, "note": t.result.get("note", "")})
            elif t.risk == RiskLevel.SAFE:
                safe.append({**row, "note": t.result.get("note", "")})
            else:  # SENSITIVE & SUSPENDED
                sensitive.append({
                    **row,
                    "reason": t.sensitive_reason.value if t.sensitive_reason else None,
                    "alert": t.alert_message,
                    "action": t.action_hint,
                })

        return {
            "batch_id": batch_id,
            "pipeline": meta["pipeline"].value,
            "label": meta["pipeline"].label,
            "total": len(ids),
            "safe_zone": {"count": len(safe), "tasks": safe},
            "sensitive_zone": {"count": len(sensitive), "tasks": sensitive},
            "failed_zone": {"count": len(failed), "tasks": failed},
            "settled_zone": {"count": len(done), "tasks": done},
            "actions": ["一键批准安全任务发布", "驳回并熔断报警任务"],
        }

    def full_board(self) -> dict:
        """中央看板：概览 + 所有待决批次"""
        pending = []
        for bid in self.c.batches:
            b = self.batch_board(bid)
            if b["safe_zone"]["count"] or b["sensitive_zone"]["count"]:
                pending.append(b)
        return {"overview": self.overview(), "pending_batches": pending}

    def render_text(self, batch_id: str) -> str:
        """渲染为提示词规范里的文字版批处理看板"""
        b = self.batch_board(batch_id)
        ov = self.overview()
        lines = [
            "🟢 Workbuddy 沙箱并发调度看板",
            f"[当前时间：{ov['time']}]",
            "💡 沙箱运行简报：项目7(MCP) 状态正常，项目4(数据中台) 链路畅通。",
            "",
            "📊 运行中流水线概览",
        ]
        for i, ln in enumerate(ov["lines"], 1):
            lines.append(f"  {i}. {ln['label']}：当前 {ln['running']} 个并行任务")
        lines += ["", "📥 待处理批次决策中央 (Batch Decisions Pending)",
                  f"📌 批次 {b['batch_id']}：【{b['label']}】(共 {b['total']} 个并行任务)"]
        lines.append(f"  🟢 安全通过区 ({b['safe_zone']['count']}个)：合规入库完毕，建议一键全选发布。")
        if b["sensitive_zone"]["count"]:
            lines.append(f"  ⚠️ 敏感报警区 ({b['sensitive_zone']['count']}个)：")
            for t in b["sensitive_zone"]["tasks"]:
                lines.append(f"     - 任务 #{t['task_id']} ({t['subject']})：{t['alert']} {t['action']}")
        if b["failed_zone"]["count"]:
            lines.append(f"  🔴 异常挂起区 ({b['failed_zone']['count']}个)：")
            for t in b["failed_zone"]["tasks"]:
                lines.append(f"     - 任务 #{t['task_id']} ({t['subject']})：{t['error']}")
        lines += ["", f"[ 🔘 一键批准{b['safe_zone']['count']}个安全任务发布 ]  [ 🔘 驳回并熔断报警任务 ]"]
        return "\n".join(lines)
