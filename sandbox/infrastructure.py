# 基础设施 mock 层 (Infrastructure Mapping — 架构 §3)
"""
公共基础设施 = 燃料库与传送带。调度任何任务前必须可调用：
  - 项目7 MCP 总线   : 底层通信与连接，统一调度 Agent / 调用外部工具
  - 项目4 数据中台   : 数据与记忆中心（聊天记录、引流数据、销售音频文本）
  - 项目5 素材中心   : 多模态仓库（生图、生视频、切片资产）
  - 项目8 微调引擎   : 模型进化出口（接收 SFT/DPO 数据）

此处用异步 mock 模拟真实远程调用的网络延迟与返回。
"""
from __future__ import annotations

import asyncio
import random
from typing import Any


async def _io_delay(lo: float = 0.05, hi: float = 0.2) -> None:
    """模拟一次远程 IO（不阻塞事件循环，支撑高并发）"""
    await asyncio.sleep(random.uniform(lo, hi))


class McpBus:
    """项目7：MCP 和 Agent 集群 — 底层通信总线"""
    name = "项目7 (MCP)"

    async def health(self) -> bool:
        await _io_delay(0.01, 0.03)
        return True

    async def invoke_agent(self, agent: str, action: str, **kw: Any) -> dict[str, Any]:
        """通过 MCP 协议统一调度某个业务 Agent"""
        await _io_delay()
        return {"agent": agent, "action": action, "ok": True, "args": kw}


class DataPlatform:
    """项目4：数据中台 — 数据与记忆中心"""
    name = "项目4 (数据中台)"

    async def health(self) -> bool:
        await _io_delay(0.01, 0.03)
        return True

    async def fetch_trend(self, subject: str) -> dict[str, Any]:
        await _io_delay()
        return {"subject": subject, "trend": "热度上升", "chat_records": random.randint(50, 500)}

    async def fetch_live_record(self, anchor: str) -> dict[str, Any]:
        await _io_delay()
        # 偶发素材缺失 → 用于演示单线程挂起不阻塞整体
        missing = random.random() < 0.1
        return {"anchor": anchor, "video_url": None if missing else f"oss://live/{anchor}.mp4",
                "duration_min": 0 if missing else random.randint(60, 180)}

    async def export_call_list(self, list_name: str, size: int = 5) -> list[str]:
        await _io_delay()
        return [f"{list_name}-客户{i:03d}" for i in range(1, size + 1)]

    async def stock_and_margin(self, product: str) -> dict[str, Any]:
        await _io_delay()
        return {"product": product,
                "stock": random.choice([5, 20, 200, 800]),
                "margin": round(random.uniform(0.03, 0.4), 2)}


class AssetCenter:
    """项目5：AI 素材管理中心 — 多模态仓库"""
    name = "项目5 (素材中心)"

    async def health(self) -> bool:
        await _io_delay(0.01, 0.03)
        return True

    async def store(self, kind: str, subject: str, tags: list[str]) -> dict[str, Any]:
        """存入资产并打标"""
        await _io_delay()
        return {"asset_id": f"{kind}-{subject}-{random.randint(1000,9999)}", "kind": kind, "tags": tags}


class FineTuneEngine:
    """项目8：模型微调 — 模型进化引擎"""
    name = "项目8 (微调引擎)"

    async def health(self) -> bool:
        await _io_delay(0.01, 0.03)
        return True

    async def submit_dataset(self, kind: str, samples: list[dict[str, Any]]) -> dict[str, Any]:
        """接收 SFT/DPO 数据"""
        await _io_delay()
        return {"dataset_id": f"{kind}-{random.randint(1000,9999)}", "kind": kind, "count": len(samples)}


class Infrastructure:
    """基础设施聚合句柄，注入到调度大脑与各流水线"""
    def __init__(self) -> None:
        self.mcp = McpBus()
        self.data = DataPlatform()
        self.assets = AssetCenter()
        self.finetune = FineTuneEngine()

    async def health_report(self) -> dict[str, bool]:
        results = await asyncio.gather(
            self.mcp.health(), self.data.health(),
            self.assets.health(), self.finetune.health(),
        )
        return {
            self.mcp.name: results[0],
            self.data.name: results[1],
            self.assets.name: results[2],
            self.finetune.name: results[3],
        }
