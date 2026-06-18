# 三大业务流水线 (Core Pipelines — 架构 §4)
"""
每条流水线实现自己的单序 SOP 链条，执行到 [人类批处理闸口] 前的全部前置处理。
低风险中间步骤静默自动跑（§6.2）；命中敏感节点则 flag_sensitive 挂起，交给调度大脑聚合上报。
"""
from __future__ import annotations

import abc
import random

from .infrastructure import Infrastructure
from .models import PipelineType, RiskLevel, SandboxTask, SensitiveReason, TaskStatus

# 合规极限词库（演示用）
BANNED_WORDS = ["最", "第一", "国家级", "顶级", "绝对", "永久"]


class Pipeline(abc.ABC):
    """流水线基类：定义 [人类批处理闸口] 前的前置处理 run_presteps"""
    pipeline_type: PipelineType

    def __init__(self, infra: Infrastructure) -> None:
        self.infra = infra

    @abc.abstractmethod
    async def run_presteps(self, task: SandboxTask) -> None:
        """执行 SOP 链条至闸口；命中敏感节点时调用 task.flag_sensitive 挂起。"""
        ...


class SocialMarketingPipeline(Pipeline):
    """业务线1：全网自媒体矩阵营销线
    SOP: 数据中台提取趋势 → RAG 增强 → 自媒体Agent生图生视频 → 素材中心打标 → [闸口] → 多渠道分发
    """
    pipeline_type = PipelineType.SOCIAL_MARKETING

    async def run_presteps(self, task: SandboxTask) -> None:
        product = task.subject

        trend = await self.infra.data.fetch_trend(product)
        task.log("数据中台", f"提取趋势/聊天记录：{trend['trend']}，聊天记录 {trend['chat_records']} 条")

        await self.infra.mcp.invoke_agent("项目2-自媒体Agent", "rag_enhance", product=product)
        task.log("RAG增强", "触发 RAG 数据增强，生成营销卖点")

        copy = task.payload.get("copy") or f"{product} 上新，最省心之选"
        img = await self.infra.assets.store("image", product, tags=["营销图", product])
        video = await self.infra.assets.store("video", product, tags=["短视频", product])
        task.log("素材中心", f"生图入库 {img['asset_id']}；生视频入库 {video['asset_id']}，已打标")
        task.result.update({"copy": copy, "image": img["asset_id"], "video": video["asset_id"]})

        # —— 敏感节点判定（§6.3）——
        hit = next((w for w in BANNED_WORDS if w in copy), None)
        if hit:
            task.flag_sensitive(
                SensitiveReason.COMPLIANCE,
                f'海报文案被识别包含极限词 "{hit}"（{copy}）',
                "[点击微调文案]",
            )
            return

        sm = await self.infra.data.stock_and_margin(product)
        if sm["stock"] < 10 or sm["margin"] < 0.05:
            task.flag_sensitive(
                SensitiveReason.COMPLIANCE,
                f"数据中台反馈该型号库存告急(库存{sm['stock']})或利润率偏低(margin {sm['margin']})",
                "[点击查看定价]",
            )
            return

        # 多渠道分发 = 批量群发上线 → 即便合规也属敏感节点，需人类一键放行
        if task.payload.get("require_publish_gate"):
            task.flag_sensitive(
                SensitiveReason.BATCH_PUBLISH,
                "素材合规、入库完毕，等待多渠道分发上线",
                "[一键发布]",
            )
        else:
            _mark_safe(task, "合规率100%，素材入库完毕，建议一键发布")


class LiveClippingPipeline(Pipeline):
    """业务线2：直播矩阵切片与海量分发线
    SOP: 获取直播录像 → 切片Agent挑高光/切片/加字幕 → 回传素材中心 → [闸口] → 矩阵号一键分发带货
    """
    pipeline_type = PipelineType.LIVE_CLIPPING

    async def run_presteps(self, task: SandboxTask) -> None:
        anchor = task.subject

        rec = await self.infra.data.fetch_live_record(anchor)
        if not rec["video_url"]:
            # 素材缺失 → 该线程报错挂起，但绝不阻塞其他线程（§6.1）
            raise FileNotFoundError(f"主播 {anchor} 的直播录像缺失，无法切片")
        task.log("数据中台", f"获取直播录像 {rec['video_url']}，时长 {rec['duration_min']} 分钟")

        await self.infra.mcp.invoke_agent("项目3-直播切片Agent", "pick_highlight", anchor=anchor)
        clips = max(3, rec["duration_min"] // 20)
        task.log("切片Agent", f"智能挑选高光段并切片，共 {clips} 条，自动加字幕")

        asset = await self.infra.assets.store("clip", anchor, tags=["直播切片", "带货", anchor])
        task.log("素材中心", f"切片回传入库 {asset['asset_id']}，画面合规校验通过")
        task.result.update({"clips": clips, "asset": asset["asset_id"]})

        _mark_safe(task, f"切片Agent已挑高光并上字幕，共 {clips} 条，画面无违规，随时可发")


class VoiceAuditPipeline(Pipeline):
    """业务线3：AI实时语音外呼与全天候销售考核线
    SOP: 导出名单 → 语音外呼 → 录音文本入RAG → 销售考核打分 → 提取SFT/DPO → 微调引擎 → [闸口] → 一键进化模型
    """
    pipeline_type = PipelineType.VOICE_AUDIT

    async def run_presteps(self, task: SandboxTask) -> None:
        customer = task.subject

        await self.infra.mcp.invoke_agent("项目1-AI实时语音", "outbound_call", customer=customer)
        task.log("语音外呼", f"对 {customer} 完成 AI 实时语音外呼，录音文本已生成")

        await self.infra.mcp.invoke_agent("项目4-数据中台", "rag_ingest", customer=customer)
        task.log("RAG", "通话录音文本导出至 RAG")

        score = random.randint(55, 98)
        verdict = "优秀话术" if score >= 85 else ("问题话术" if score < 70 else "合格")
        task.log("销售考核", f"项目6 自动质检打分：{score} 分（{verdict}）")
        task.result.update({"score": score, "verdict": verdict})

        # 提取 SFT/DPO 样本
        sample = {"customer": customer, "score": score, "verdict": verdict}
        ds_kind = "DPO" if verdict != "合格" else "SFT"
        task.payload["dataset_sample"] = sample
        task.payload["dataset_kind"] = ds_kind
        task.log("数据提取", f"提取为 {ds_kind} 数据样本，待汇入微调引擎")

        # 一键进化模型 = 不可逆的模型迭代 → 敏感节点，必须人类确认（§6.3）
        if task.payload.get("require_evolve_gate"):
            task.flag_sensitive(
                SensitiveReason.COMPLIANCE,
                f"已积累 {ds_kind} 样本，等待确认是否汇入 项目8 进化模型",
                "[确认一键进化模型]",
            )
        else:
            _mark_safe(task, f"{verdict}，{ds_kind} 样本已就绪，可汇入微调引擎")


def _mark_safe(task: SandboxTask, note: str) -> None:
    """落入安全通过区：低风险免打扰，等待批次内一键批准"""
    task.risk = RiskLevel.SAFE
    task.status = TaskStatus.SUSPENDED   # 仍需在闸口聚合，但归入安全区
    task.result["note"] = note
    task.log("闸口", f"安全通过区：{note}")


PIPELINE_REGISTRY: dict[PipelineType, type[Pipeline]] = {
    PipelineType.SOCIAL_MARKETING: SocialMarketingPipeline,
    PipelineType.LIVE_CLIPPING: LiveClippingPipeline,
    PipelineType.VOICE_AUDIT: VoiceAuditPipeline,
}
