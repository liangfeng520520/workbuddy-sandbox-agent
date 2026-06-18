# 端到端演示：不依赖 HTTP 服务，直接驱动调度大脑跑通三条流水线
"""
运行: python -m sandbox.demo
验证：多线程并发 → 批处理看板聚合 → 安全区一键批准 / 敏感区驳回熔断
"""
from __future__ import annotations

import asyncio
import sys

# Windows 控制台默认 GBK，强制 UTF-8 以输出看板 emoji
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from .conductor import WorkflowConductor
from .dashboard import DashboardService
from .models import BatchSubmission, DecisionRequest, PipelineType


async def main() -> None:
    c = WorkflowConductor()
    d = DashboardService(c)

    print("=" * 60)
    print("沙箱运行简报：", await d.briefing())
    print("=" * 60)

    # 业务线1：批量 6 个商品营销（含极限词触发合规报警）
    b1 = await c.submit_batch(BatchSubmission(
        pipeline=PipelineType.SOCIAL_MARKETING,
        subjects=["iPad", "MacBook", "AirPods", "iPhone", "iMac", "Watch"],
        payload={"copy": "全场好物上新"},
    ))
    # 单独制造一个极限词命中
    for tid in c.batches[b1]:
        if c.tasks[tid].subject == "iPad":
            c.tasks[tid].payload["copy"] = "iPad 最省电之选"

    # 业务线2：批量 12 个主播切片（偶发素材缺失 → 线程报错不阻塞）
    b2 = await c.submit_batch(BatchSubmission(
        pipeline=PipelineType.LIVE_CLIPPING,
        subjects=[f"主播{i:02d}" for i in range(1, 13)],
    ))

    # 业务线3：500 路并发外呼考核
    b3 = await c.submit_batch(BatchSubmission(
        pipeline=PipelineType.VOICE_AUDIT,
        subjects=[f"客户{i:03d}" for i in range(1, 501)],
    ))

    # 等三批跑到闸口
    await asyncio.gather(c.wait_batch(b1), c.wait_batch(b2), c.wait_batch(b3))

    print("\n并发概览：", d.overview())
    print("\n" + d.render_text(b1))
    print("\n" + d.render_text(b2))

    # 人类批处理决策：批准安全区、驳回敏感区
    print("\n>>> 对批次1 执行：一键批准安全 + 驳回熔断敏感")
    print(c.apply_decision(DecisionRequest(batch_id=b1, approve_safe=True, reject_sensitive=True)))
    print(">>> 对批次2 一键批准全部安全切片")
    print(c.apply_decision(DecisionRequest(batch_id=b2, approve_safe=True)))
    print(">>> 对批次3(语音) 一键批准，汇入微调引擎")
    r3 = c.apply_decision(DecisionRequest(batch_id=b3, approve_safe=True))
    print(f"批次3 批准 {len(r3['approved'])} 个语音考核任务")

    # 决策后看板
    print("\n决策后 批次1 看板：")
    print(d.render_text(b1))


if __name__ == "__main__":
    asyncio.run(main())
