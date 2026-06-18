# 生态沙箱 Agent · 简历版（MCP Gateway 架构 / 亮点 · 难点 · 优化点）

> 项目9：Workbuddy 生态沙箱 Agent 调度引擎
> 架构基线：8 个异构 Agent 经 MCP Gateway 统一收口，由调度大脑编排为 3 条高并发流水线
> 文档用途：简历项目描述、面试话术、亮点/难点/优化点提炼
> 文档日期：2026-06-18

---

## 0. 项目一句话（简历项目栏）

**Workbuddy 生态沙箱 Agent 调度引擎** ｜ Python · FastAPI · asyncio · MCP Gateway · LangGraph · SQLite

面向电商多 Agent 场景的企业级**工作流编排与人机协同平台**：将 8 个异构 AI 子系统（实时语音、自媒体、切片、销售考核、数据中台、素材中心、MCP 集群、模型微调）经**自研 MCP Gateway 统一收口**，由调度大脑解耦归流为 **3 条高并发业务流水线**；落地并发隔离、阈值熔断、Human-in-the-Loop 批处理决策、跨系统 SOP 进度对齐、多租户鉴权配额与 Token 全链路计量，实现「员工管干活 / 老板管放行」的双视角协同。

> 价值定位：前 8 个项目证明「能做出单个 AI 能力」，项目9 证明「能把异构 Agent 治理成一个平台」——从写功能到搭中台的跃迁。

---

## 1. 核心亮点（Highlights）

### 1.1 架构：8 → 3 → 1 解耦归流 + Gateway 星型收口

- **8 个 Agent → 3 条流水线 → 1 个调度大脑**：按业务语义归流（自媒体营销 / 直播切片 / 语音外呼考核），清晰区分「业务组件层 vs 基础设施层」（项目4 数据 / 项目5 素材 / 项目7 总线 / 项目8 微调 三线共用）。
- **MCP Gateway 星型收口**：把「N 个调用方 × M 个 Agent 点对点直连（N×M 连接）」收敛为「全部走网关」的星型治理，调用方只认一个地址 + 一把 API Key，新增 Agent 仅需注册一条 + 一张工具映射。

### 1.2 MCP Gateway：统一入口 · 协议桥 · 路由 · 治理（最核心亮点）

| 组件 | 能力 |
| --- | --- |
| **Service Registry** | 服务/工具注册发现 + 健康探活 + 命名空间隔离（`项目2.start_workflow`） |
| **MCP Client Manager** | Streamable HTTP 长连接池，握手一次终身复用，自动重连/超时控制 |
| **Router** | 能力路由 + **动态工具加载**（按业务线只下发相关工具，解决 30+ 工具撑爆 Context Window） |
| **六层中间件链** | AuthN → AuthZ → Quota/RateLimit → Trace → Cache → CircuitBreaker |
| **Protocol Bridge** | REST ⇄ MCP `tools/call` ⇄ SSE 进度互转，调用方对下游协议完全无感 |

**核心收获**：「**换实现不换接口**」——某 Agent 从 REST 升级为原生 MCP server，只改注册项 `transport` 字段，调用方零感知。

### 1.3 并发：一对象一线程隔离 + 业务线级 Semaphore 熔断

- 每个对象独立 `asyncio.Task`，**单任务异常落 FAILED，绝不阻塞同批其他任务**；
- 每条业务线独立 `Semaphore` 限流（社媒 30 / 切片 12 / 语音 200），超出排队防资源击穿；
- 支撑「50 商品 / 15 主播流 / 500 路外呼」量级并行调度。

### 1.4 人机协同：批处理闸口（员工干活 · 老板放行）

低风险中间步骤**静默执行**；敏感节点（资金扣减 / 批量群发上线 / 合规告警）**统一挂起**，聚合成「🟢安全区 / ⚠️报警区 / 🔴异常区」三态看板；老板**一键批准 / 驳回熔断**，单条可微调放行。把 LangGraph 单流程 `interrupt()` 升级为**跨任务批量聚合决策**，解决高并发下「散点弹窗不可扩展」的真实痛点。

### 1.5 真实集成 + 跨系统 SOP 进度对齐

- **透传接入**：对接项目2（FastAPI + LangGraph + JWT + PG Checkpointer），沙箱负责「启动 → 观测 → 回收 → 计量」，人工选题/审稿**跳转项目2 自己的前端**完成，不重复造轮子；
- **SOP 对齐**：把沙箱 6 步 SOP 与项目2 的 5 节点 + 2 个 `interrupt` 一一映射，从 `interrupt_info`/`node_metrics`/`values` 多源信号折算统一 `sop_step`，`max()` 单调推进、审稿驳回按业务语义合法回退；
- **离线降级**：外部 Agent 不可达自动降级 Mock，JWT 过期自动重登，保证联调/演示不中断。

### 1.6 多租户 + 计量 + 工程化

- **多租户隔离**：员工身份 → Gateway 租户 → 可见工具子集，自媒体员工物理上调不到切片/语音 Agent（AuthZ 403 拦截）；
- **Token 全链路计量**：以节点级真实 usage 为权威口径去重，按员工/业务线/agent/天聚合做成本核算，`trace_id` 贯穿可还原完整链路；
- **工程**：Pydantic v2 领域建模 + SQLite write-through 持久化（重启可恢复）+ pytest 覆盖隔离/降级/SOP/闸口权限核心路径。

---

## 2. 核心难点（Challenges & Solutions）

> 难点是简历含金量所在——讲清「难在哪 + 怎么解」。

### 2.1 异构协议统一（REST / SSE / MCP）

**难点**：8 个 Agent 鉴权（JWT/无）、交互（一次性 REST / SSE 流式 / MCP 长连）、人工节点（自带 `interrupt`/沙箱闸口）全不一致。
**解法**：MCP Gateway 的 Protocol Bridge + `ExternalAgentClient` 适配层，编排层只认「启动/观测/回收/计量」四原语，协议差异下沉到 adapter 与网关。

### 2.2 跨系统状态不同步

**难点**：外部 Agent 关键状态散落在 `interrupt_info`/`node_metrics`/`values` 不同字段，且人工交互发生在子 Agent 自己前端，沙箱无法直接感知。
**解法**：后台 `sync_external_tasks()` 轮询 + SSE 事件双通道，多源信号折算统一 `sop_step`；`max()` 保证单调不回退，同时识别「审稿驳回」这类业务级合法回退。

### 2.3 高并发隔离与防雪崩

**难点**：500 路语音外呼并发，既要互不阻塞，又不能压垮下游 LLM/数据库。
**解法**：一对象一 Task 隔离 + 业务线级 Semaphore 熔断 + 单任务 try/except 落 FAILED；下游不可达自动降级 Mock、CircuitBreaker 熔断 + 半开探测，保证灰度安全。

### 2.4 30+ 工具撑爆 Context Window

**难点**：Agent 数量增长后，把所有工具说明塞进 Prompt 会导致 Context 爆炸、token 浪费。
**解法**：Gateway Router **动态工具加载**——按调用方业务线只下发相关工具描述子集，自媒体线不加载切片工具。

### 2.5 人机协同的「聚合而非打断」

**难点**：高并发下逐任务弹窗不可扩展，但敏感操作（扣款/群发/合规）必须人审。
**解法**：低风险静默执行，敏感节点挂起后聚合成批次表格，等批次大部分完成再一次性呈递安全区/报警区，老板批量决策。

### 2.6 Token 计量的真实性与去重

**难点**：SSE 逐 token 的 `llm_end usage` 与节点级 `node_metrics` 易重复累加；结构化输出拿不到 usage。
**解法**：以节点级 `total` 为权威口径不重复计；结构化场景用「JSON Mode + 手动解析」仍能取到 token。

---

## 3. 优化点（后续规划 / 技术演进）

| 方向 | 优化价值（简历表述） |
| --- | --- |
| **实时性** | 轮询 → SSE/WebSocket 推送节点事件，SOP 亚秒级更新，仅变化时推送 |
| **任务模型统一** | 合并 v2 批处理与 v3 工作台两条任务线，员工任务亦走统一 SOP 引擎，看板按 source 分区 |
| **持久化升级** | SQLite → PostgreSQL；引入 Alembic migration 与历史报表/审计 |
| **任务队列** | 单进程内存 → Redis List + 分布式锁（`LPUSH`/`BRPOP` + `SET NX EX`），支撑多 worker、崩溃恢复、僵尸任务清理 |
| **鉴权升级** | mock 登录 → JWT/Session，看板与决策接口加 `Depends` 防越权，账号单一数据源 |
| **配置部署** | 全走 `.env` + `pydantic-settings`；docker-compose 一键拉起沙箱 + Gateway + 8 Agent + PG；演进 Serverless/SAE + CLB + 健康检查 + 优雅关闭 |
| **可观测性** | 接入 LangSmith / 自建大盘：各线并发、Agent 在线状态、节点耗时与失败率、Token 成本饼图 |
| **公共能力沉淀** | LLM/RAG/Memory/Prompt 四大公共 MCP Server 复用，业务 Agent 即插即用免配多套密钥 |

---

## 4. 简历 Bullet 模板（挑 4~6 条）

1. 设计并实现 **8 个异构 Agent → 3 条流水线 → 1 个调度大脑** 的 asyncio 编排引擎，支持批次级并发与业务线 Semaphore 阈值熔断（社媒30/切片12/语音200），单任务失败隔离不阻塞同批其他任务，支撑 500 路并发量级。
2. 自研 **MCP Gateway 统一收口** 8 个 Agent 调用：Service Registry 服务发现 + MCP Client Manager 长连接池 + Router 动态工具加载 + 六层中间件治理链，把 N×M 点对点连接收敛为星型治理，落地「换实现不换接口」。
3. 攻克 **REST/SSE/MCP 异构协议统一**：Protocol Bridge 三协议互转，编排层只认「启动/观测/回收/计量」四原语，新增 Agent 仅需注册一条 + 一张工具映射。
4. 落地 **Human-in-the-Loop 批处理闸口**，将合规/资金/群发类敏感节点聚合为安全区/报警区/异常区三态看板，老板一键批准或驳回熔断，把高并发下不可扩展的散点中断重构为批量决策。
5. 攻克 **跨系统 SOP 进度对齐**：从 `interrupt_info`/`node_metrics`/`values` 多源信号折算统一 `sop_step`，`max()` 单调推进 + 业务级合法回退，解决外部 Agent 状态与内部流程图不同步。
6. 实现 **多租户鉴权配额 + Token 全链路计量**，员工身份映射 Gateway 租户做工具级 AuthZ 隔离与 token 预算管控，`trace_id` 贯穿全链路，问题定位从小时级压缩至分钟级。
7. 构建**双视角平台**（员工 SOP 工作台 / 老板只读决策看板）+ SQLite 持久化重启恢复 + pytest 核心链路回归 + 外部 Agent 离线自动降级 Mock 的灰度安全策略。

---

## 5. ATS / 面试关键词

`Agent Orchestration` · `Multi-Agent` · `MCP Gateway` · `Service Registry` · `Streamable HTTP` · `Dynamic Tool Loading` · `Protocol Bridge` · `Workflow Engine` · `FastAPI` · `asyncio` · `LangGraph` · `Human-in-the-Loop` · `Semaphore 熔断` · `Multi-tenant RBAC` · `AuthZ` · `Quota/RateLimit` · `CircuitBreaker` · `JWT` · `Pydantic v2` · `SQLite` · `Token Metering` · `SOP 对齐` · `trace_id 全链路` · `Graceful Degradation`

---

## 6. 技术栈速查

| 类别 | 技术 |
| --- | --- |
| 后端 | Python 3 · FastAPI · asyncio · Pydantic v2 · httpx |
| 网关 | MCP Gateway（Streamable HTTP · Service Registry · Router · 中间件链） |
| 集成 | LangGraph REST/SSE · MCP · JWT · PostgreSQL Checkpointer（项目2） |
| 存储 | SQLite（任务 / 批次 / Token / CallRecord 持久化） |
| 前端 | 原生 HTML/CSS/JS（老板看板 + 员工工作台，工业终端美学） |
| 测试 | pytest |
| 架构模式 | 编排层 · 网关治理 · 协议桥 · 透传模式 · Human-in-the-Loop · 离线降级 · 多租户 |

---

## 7. 一分钟讲述（面试开场）

> 「这是一个多 Agent 编排平台。我把公司 8 个独立的 AI 系统，通过一个自研的 MCP Gateway 统一收口，再由调度大脑归流成 3 条高并发流水线。员工在工作台里只能操作自己业务线的 Agent，干完活提交到闸口；敏感操作不逐个弹窗打扰，而是聚合成安全区/报警区给老板批量决策。技术上解决了三件难事：异构协议（REST/SSE/MCP）统一、跨系统进度对齐、高并发隔离与熔断降级。整套编排层对接入协议完全无感——换 Agent、换协议都不用动核心代码，这是我最满意的设计。」
