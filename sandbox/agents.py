# Agent 注册表与 SOP 定义 (REQUIREMENTS §3 / §4 / §5)
"""
8 个 agent 的定义：核心业务 agent（员工直接操作）+ 共享基础设施 agent。
每个 agent 的动作带 token 成本与 SOP 步骤映射。
SOP_STEPS 定义三条线的流程节点，供进度步进器使用。
"""
from __future__ import annotations

from .models import AgentActionDef, AgentDef, AgentType, PipelineType

A = AgentActionDef  # 简写


# ---------- 三条业务线 SOP 步骤定义 (REQUIREMENTS §5.1) ----------
SOP_STEPS: dict[PipelineType, list[str]] = {
    PipelineType.SOCIAL_MARKETING: [
        "提取趋势", "RAG增强", "生图生视频", "打标入库", "[闸口]人审", "多渠道分发",
    ],
    PipelineType.LIVE_CLIPPING: [
        "取录像", "挑高光切片", "加字幕", "回传素材中心", "[闸口]人审", "矩阵号分发",
    ],
    PipelineType.VOICE_AUDIT: [
        "导出名单", "AI外呼", "文本入RAG", "质检打分", "提取SFT/DPO", "[闸口]人审", "汇入微调",
    ],
}


# ---------- Agent 注册表 ----------
AGENTS: dict[str, AgentDef] = {

    # ===== 业务线1：自媒体营销 =====
    "social_agent": AgentDef(
        key="social_agent", name="自媒体 Agent", project_no="项目2",
        type=AgentType.CORE, pipeline=PipelineType.SOCIAL_MARKETING, icon="📈",
        summary="生成营销文案、海报、短视频并打标入库",
        actions=[
            A(key="fetch_trend", label="拉取趋势", token_in=200, token_out=300, sop_step=1,
              desc="从数据中台提取热度与聊天记录摘要"),
            A(key="gen_copy", label="生成文案", token_in=400, token_out=800, sop_step=2,
              desc="RAG 增强生成营销文案（合规校验）"),
            A(key="gen_poster", label="生成海报", token_in=600, token_out=2400, sop_step=3,
              desc="文生图生成营销海报"),
            A(key="gen_video", label="生成短视频", token_in=1500, token_out=6500, sop_step=3,
              desc="生成带货短视频"),
            A(key="regen", label="改 Prompt 重生", token_in=500, token_out=2000, sop_step=3,
              desc="调整 prompt 重新生成（token 叠加）"),
            A(key="submit_assets", label="提交素材中心", token_in=100, token_out=100, sop_step=4,
              desc="打标入库，进入人审闸口"),
        ],
    ),

    # ===== 业务线2：直播切片 =====
    "clip_agent": AgentDef(
        key="clip_agent", name="直播切片 Agent", project_no="项目3",
        type=AgentType.CORE, pipeline=PipelineType.LIVE_CLIPPING, icon="🎬",
        summary="挑高光、切片、加字幕并回传",
        actions=[
            A(key="fetch_record", label="拉取录像", token_in=200, token_out=200, sop_step=1,
              desc="从数据中台获取直播录像源"),
            A(key="pick_highlight", label="自动挑高光", token_in=800, token_out=1200, sop_step=2,
              desc="AI 挑选高光段并生成切片列表"),
            A(key="adjust_timeline", label="调整时间轴", token_in=300, token_out=300, sop_step=2,
              desc="员工手动微调切片起止点"),
            A(key="add_subtitle", label="加字幕", token_in=400, token_out=600, sop_step=3,
              desc="为切片自动生成并烧入字幕"),
            A(key="submit_assets", label="提交素材中心", token_in=100, token_out=100, sop_step=4,
              desc="切片回传入库，进入人审闸口"),
        ],
    ),

    # ===== 业务线3：语音考核 =====
    "voice_agent": AgentDef(
        key="voice_agent", name="AI 实时语音 Agent", project_no="项目1",
        type=AgentType.CORE, pipeline=PipelineType.VOICE_AUDIT, icon="📞",
        summary="导入名单、发起外呼、生成通话转写",
        actions=[
            A(key="import_list", label="导入名单", token_in=200, token_out=200, sop_step=1,
              desc="从数据中台导出客户名单"),
            A(key="make_call", label="发起外呼", token_in=800, token_out=1700, sop_step=2,
              desc="AI 实时语音外呼并录音"),
            A(key="transcribe", label="生成通话转写", token_in=600, token_out=900, sop_step=3,
              desc="录音转文本并送入 RAG"),
        ],
    ),
    "audit_agent": AgentDef(
        key="audit_agent", name="AI 销售考核 Agent", project_no="项目6",
        type=AgentType.CORE, pipeline=PipelineType.VOICE_AUDIT, icon="📊",
        summary="质检打分、话术标注、提取训练样本",
        actions=[
            A(key="score", label="自动质检打分", token_in=1200, token_out=1800, sop_step=4,
              desc="按开场/挖需/异议/促单维度打分"),
            A(key="annotate", label="标注优秀/问题话术", token_in=400, token_out=600, sop_step=5,
              desc="标注并提取 SFT/DPO 样本"),
            A(key="submit_dataset", label="提交微调引擎", token_in=100, token_out=100, sop_step=6,
              desc="样本汇入待训练集，进入人审闸口"),
        ],
    ),

    # ===== 共享基础设施 agent =====
    "data_platform": AgentDef(
        key="data_platform", name="数据中台", project_no="项目4",
        type=AgentType.SHARED, pipeline=None, icon="🗄️",
        summary="数据与记忆中心：聊天记录 / 名单 / 录像源",
        actions=[
            A(key="query", label="查询数据集", token_in=200, token_out=100,
              desc="检索可用数据集"),
            A(key="preview", label="预览数据", token_in=100, token_out=200,
              desc="预览聊天记录/名单/录像源"),
        ],
    ),
    "asset_center": AgentDef(
        key="asset_center", name="素材管理中心", project_no="项目5",
        type=AgentType.SHARED, pipeline=None, icon="🖼️",
        summary="多模态仓库：生图 / 生视频 / 切片资产",
        actions=[
            A(key="browse", label="浏览资产库", token_in=80, token_out=120,
              desc="浏览已入库的多模态资产"),
            A(key="filter_tag", label="按标签筛选", token_in=80, token_out=120,
              desc="按标签检索资产"),
        ],
    ),
    "finetune_engine": AgentDef(
        key="finetune_engine", name="模型微调引擎", project_no="项目8",
        type=AgentType.SHARED, pipeline=None, icon="🧠",
        summary="模型进化出口：接收 SFT/DPO 数据",
        actions=[
            A(key="view_dataset", label="查看待汇入数据集", token_in=150, token_out=200,
              desc="查看累积的 SFT/DPO 样本量"),
            A(key="submit_train", label="提交训练", token_in=100, token_out=100,
              desc="触发模型迭代（敏感闸口，需老板确认）"),
        ],
    ),
    "mcp_bus": AgentDef(
        key="mcp_bus", name="MCP 集群", project_no="项目7",
        type=AgentType.SHARED, pipeline=None, icon="🔌",
        summary="底层通信总线（只读监控）",
        actions=[
            A(key="topology", label="查看连接拓扑", token_in=0, token_out=0,
              desc="查看各 agent 在总线上的连接状态"),
            A(key="health", label="查看总线健康", token_in=0, token_out=0,
              desc="查看 MCP 总线健康度"),
        ],
    ),
}


# 每条业务线可点击的 agent key 列表（核心在前，共享在后）— REQUIREMENTS §3.2
PIPELINE_AGENTS: dict[PipelineType, list[str]] = {
    PipelineType.SOCIAL_MARKETING: ["social_agent", "data_platform", "asset_center"],
    PipelineType.LIVE_CLIPPING: ["clip_agent", "data_platform", "asset_center"],
    PipelineType.VOICE_AUDIT: ["voice_agent", "audit_agent", "data_platform", "finetune_engine"],
}


def agents_for_pipeline(pipeline: PipelineType) -> list[AgentDef]:
    return [AGENTS[k] for k in PIPELINE_AGENTS[pipeline]]


def get_action(agent_key: str, action_key: str) -> AgentActionDef | None:
    agent = AGENTS.get(agent_key)
    if not agent:
        return None
    return next((a for a in agent.actions if a.key == action_key), None)


# ============================================================
# 外部真实 agent 接入端点 (单个agent集成文档.md §4.2)
# 只有配置在此的 agent 会走真实调用；其余仍用沙箱内 mock。
# social_agent → 项目2 小红书运营 Agent (LangGraph REST/SSE, 透传模式)
# ============================================================
EXTERNAL_ENDPOINTS: dict[str, dict] = {
    "social_agent": {
        "kind": "rest_langgraph",
        "base_url": "http://localhost:8000",
        "api_prefix": "/api/v1",
        "frontend_url": "http://localhost:5173",   # 项目2 Vue 前端,透传目标
        "auth": {"username": "sandbox", "password": "sandbox123"},
        # 沙箱动作 → 项目2 调用方式
        #   start       : 调 /workflow/start,返回选题
        #   passthrough : 需人工,返回透传链接让员工去项目2 前端完成
        "action_map": {
            "fetch_trend":   {"call": "start"},                        # 启动=生成选题
            "gen_copy":      {"call": "passthrough", "to": "select_topic"},  # 选题→写稿
            "gen_poster":    {"call": "passthrough", "to": "review"},        # 审稿→配图
            "gen_video":     {"call": "passthrough", "to": "review"},
            "regen":         {"call": "passthrough", "to": "review"},
            "submit_assets": {"call": "collect"},                      # 回收产物+token
        },
    },
}


def external_endpoint(agent_key: str) -> dict | None:
    return EXTERNAL_ENDPOINTS.get(agent_key)

