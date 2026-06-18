# 任务领域模型 (Domain Models)
"""
对应架构文档 §5 / §6：沙箱任务、状态机、风险等级、流水线类型。
"""
from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class PipelineType(str, Enum):
    """三大核心业务线 (架构 §4)"""
    SOCIAL_MARKETING = "Pipeline_Social_Marketing"   # 业务线1：全网自媒体矩阵营销
    LIVE_CLIPPING = "Pipeline_Live_Clipping"          # 业务线2：直播矩阵切片分发
    VOICE_AUDIT = "Pipeline_Voice_Audit"              # 业务线3：AI语音外呼与考核

    @property
    def label(self) -> str:
        return {
            PipelineType.SOCIAL_MARKETING: "全网自媒体矩阵营销线",
            PipelineType.LIVE_CLIPPING: "直播矩阵切片分发线",
            PipelineType.VOICE_AUDIT: "AI智能外呼与考核线",
        }[self]


class TaskStatus(str, Enum):
    """线程状态机 (架构 §6.1 多线程隔离)"""
    PENDING = "PENDING"            # 待调度
    RUNNING = "RUNNING"            # 沙箱内执行中
    SUSPENDED = "SUSPENDED"        # 临门一脚，挂起待人类决策
    FAILED = "FAILED"              # 线程报错（不阻塞其他线程）
    APPROVED = "APPROVED"          # 人类批准，已放行
    REJECTED = "REJECTED"          # 人类驳回/熔断
    COMPLETED = "COMPLETED"        # 全流程闭环完成


class RiskLevel(str, Enum):
    """阈值熔断风险等级 (架构 §6.2 / §6.3)"""
    SAFE = "SAFE"                  # 低风险免打扰，静默自动通过
    SENSITIVE = "SENSITIVE"        # 敏感节点：资金扣减/批量群发/合规报警


class SensitiveReason(str, Enum):
    """三类敏感节点判定 (架构 §6.3)"""
    FUND_DEDUCTION = "资金扣减"
    BATCH_PUBLISH = "批量群发上线"
    COMPLIANCE = "敏感合规"


class StepLog(BaseModel):
    """SOP 链条单步执行记录"""
    step: str
    detail: str
    ts: datetime = Field(default_factory=datetime.now)


class SandboxTask(BaseModel):
    """沙箱内一个独立执行线程的任务实体"""
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    pipeline: PipelineType
    batch_id: str                                   # 所属批次
    subject: str                                    # 任务对象（商品名/主播名/名单名）
    payload: dict[str, Any] = Field(default_factory=dict)

    status: TaskStatus = TaskStatus.PENDING
    risk: RiskLevel = RiskLevel.SAFE
    sensitive_reason: Optional[SensitiveReason] = None
    alert_message: Optional[str] = None             # 敏感报警区展示文案
    action_hint: Optional[str] = None               # 决策操作入口提示

    # v3.0 扩展：归属员工 / SOP 进度 / token 累计
    owner_employee: Optional[str] = None            # 任务归属员工 id
    sop_step: int = 0                               # 当前 SOP 节点序号（0 = 未开始）
    token_total: int = 0                            # 该任务累计 token 消耗

    steps: list[StepLog] = Field(default_factory=list)
    result: dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None

    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)

    def log(self, step: str, detail: str) -> None:
        self.steps.append(StepLog(step=step, detail=detail))
        self.updated_at = datetime.now()

    def flag_sensitive(self, reason: SensitiveReason, msg: str, hint: str) -> None:
        """命中敏感节点 → 挂起，等待批处理决策"""
        self.risk = RiskLevel.SENSITIVE
        self.sensitive_reason = reason
        self.alert_message = msg
        self.action_hint = hint
        self.status = TaskStatus.SUSPENDED
        self.updated_at = datetime.now()


class BatchSubmission(BaseModel):
    """人类下达的批量任务指令"""
    pipeline: PipelineType
    subjects: list[str] = Field(..., min_length=1, description="批量对象列表，每个对象创建独立线程")
    payload: dict[str, Any] = Field(default_factory=dict)


class DecisionRequest(BaseModel):
    """人类在看板上的批处理决策"""
    batch_id: str
    approve_safe: bool = True       # 一键批准安全区
    reject_sensitive: bool = True   # 驳回并熔断报警区
    approve_task_ids: list[str] = Field(default_factory=list)  # 指定放行的敏感任务（人工微调后）


# ============================================================
# v3.0 多角色工作台 — 角色 / Agent / Token 计量 (REQUIREMENTS §2/§3/§7)
# ============================================================

class Role(str, Enum):
    """角色：员工绑定单条业务线；老板看全局只读看板"""
    EMPLOYEE = "EMPLOYEE"
    BOSS = "BOSS"


class Employee(BaseModel):
    """员工 / 老板账号 (mock 登录)"""
    id: str
    name: str
    role: Role
    pipeline: Optional[PipelineType] = None         # 员工绑定的业务线；老板为 None


class AgentType(str, Enum):
    CORE = "CORE"        # 核心业务 agent，员工直接操作干活
    SHARED = "SHARED"    # 共享基础设施 agent，员工可点开查看/取数


class AgentActionDef(BaseModel):
    """agent 的一个可执行动作（含 token 成本与对应 SOP 步骤）"""
    key: str
    label: str
    token_in: int = 0
    token_out: int = 0
    sop_step: int = 0       # 该动作推进到的 SOP 节点序号（0 = 不推进）
    desc: str = ""


class AgentDef(BaseModel):
    """agent 定义（注册表条目）"""
    key: str
    name: str
    project_no: str                         # 项目编号，如 "项目2"
    type: AgentType
    pipeline: Optional[PipelineType] = None  # 归属业务线；共享 agent 为 None（三线共用）
    icon: str = "▣"
    summary: str = ""
    actions: list[AgentActionDef] = Field(default_factory=list)


class ActionRequest(BaseModel):
    """员工在 agent 操作台执行某动作"""
    task_id: Optional[str] = None           # 关联任务；None 则在该 agent 上新建任务
    subject: Optional[str] = None           # 新建任务时的对象名
    params: dict[str, Any] = Field(default_factory=dict)


class TokenRecord(BaseModel):
    """单次 agent 动作的 token 记账条目 (REQUIREMENTS §7.2)"""
    employee: str
    pipeline: PipelineType
    agent: str                              # agent key
    action: str
    task_id: Optional[str] = None
    token_in: int = 0
    token_out: int = 0
    ts: datetime = Field(default_factory=datetime.now)

    @property
    def total(self) -> int:
        return self.token_in + self.token_out


class LoginRequest(BaseModel):
    employee_id: str

