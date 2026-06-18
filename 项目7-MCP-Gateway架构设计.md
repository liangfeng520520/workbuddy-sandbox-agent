# 项目7 演进：真正的 MCP Gateway 架构设计

> 从「MCP 集群（只读监控的 mcp_bus）」演进为「企业级 MCP Gateway（统一入口 · 协议桥 · 路由 · 治理）」
> 关联：项目9 生态沙箱调度引擎 · 项目1/2/3/6 业务 Agent · 项目4/5/8 基础设施
> 文档日期：2026-06-18

---

## 1. 背景与目标

### 1.1 现状痛点（演进前）

| 维度 | 现状 | 问题 |
| --- | --- | --- |
| 接入方式 | 项目9 用 `EXTERNAL_ENDPOINTS` + `Project2Client` **点对点直连**项目2 | 每接一个 Agent 写一个 client，N 个 Agent × M 个调用方 = N×M 连接，不可扩展 |
| 项目7 角色 | 沙箱里只是 `mcp_bus` mock，topology/health **只读监控** | 名为「总线」实则没承载任何流量 |
| 协议 | 项目2 是 REST/SSE，未来有 MCP server，还有裸 LLM | 异构协议散落在各调用方，重复适配 |
| 公共能力 | LLM 调用 / RAG / Memory / Prompt 分散在各子项目 | 重复造轮子，配置一堆 key |
| 治理 | 无统一鉴权、配额、限流、链路追踪 | 谁调了谁、花了多少 token、为什么慢，无法回答 |
| 上下文 | 30+ 工具说明全塞进 Agent Prompt | Context Window 爆炸，token 浪费 |

### 1.2 演进目标

把项目7 从「监控视图」升级为**所有 Agent ↔ 工具/服务调用的唯一收口**——一个**MCP Gateway**：

```
演进前：项目9 ─直连─▶ 项目2
        项目9 ─直连─▶ 项目3   (N×M 点对点)
        项目9 ─直连─▶ 项目6

演进后：项目9 ─┐
        项目2 ─┤
        项目3 ─┼─▶ 【MCP Gateway 项目7】─▶ 下游 MCP Server 矩阵
        其他  ─┘    (唯一入口 · 协议桥 · 路由 · 治理)
```

**四大能力目标**（呼应项目7 原始需求）：
1. **统一入口与协议桥**：REST ⇄ MCP（Streamable HTTP）互通，调用方无感协议差异。
2. **路由与动态工具加载**：按能力/项目路由，仅把相关工具喂给当前 Agent，省 Context 与 token。
3. **多租户安全与配额**：按项目维度鉴权、限流、token 配额，防越权与额度击穿。
4. **全链路可观测**：`trace_id` 贯穿，定位「这通调用为什么慢/为什么贵」。

---

## 2. 整体架构分层

```
┌──────────────────────────────────────────────────────────────────────┐
│                          调用方 (Consumers)                            │
│   项目9 沙箱调度大脑 · 项目2/3/6 业务 Agent · 未来任意新 Agent          │
└───────────────┬──────────────────────────────────┬───────────────────┘
                │ REST (sandbox/裸调用方)            │ MCP Streamable HTTP (MCP 原生 Agent)
                ▼                                    ▼
┌──────────────────────────────────────────────────────────────────────┐
│                    🚪 MCP GATEWAY (项目7 核心)                         │
│  ┌────────────────────────────────────────────────────────────────┐  │
│  │  Ingress 双协议入口   [REST API]   [MCP Server 门面(聚合工具目录)] │  │
│  ├────────────────────────────────────────────────────────────────┤  │
│  │  中间件链  AuthN → AuthZ → Quota/RateLimit → Trace → Cache → CB   │  │
│  ├────────────────────────────────────────────────────────────────┤  │
│  │  Router 路由调度   (能力路由 + 动态工具加载 + 命名空间隔离)        │  │
│  ├────────────────────────────────────────────────────────────────┤  │
│  │  Service Registry 注册中心    │   MCP Client Manager 连接池        │  │
│  │  (服务/工具发现·健康·权限)     │   (Streamable HTTP 长连·重连)      │  │
│  ├────────────────────────────────────────────────────────────────┤  │
│  │  Protocol Bridge 协议桥 (REST ⇄ MCP tools/call ⇄ SSE 进度)        │  │
│  └────────────────────────────────────────────────────────────────┘  │
└───────────────┬───────────────────────────────────┬──────────────────┘
                ▼                                     ▼
┌───────────────────────────────┐   ┌───────────────────────────────────┐
│   公共能力 MCP Server (复用)   │   │   业务 Agent MCP Server (封装)       │
│  • LLM Gateway MCP (多模型路由)│   │  • 项目2 自媒体 (LangGraph→MCP 封装) │
│  • RAG MCP (多租户知识库)      │   │  • 项目3 切片 / 项目1 语音 / 项目6 考核│
│  • Memory MCP (会话+用户画像)  │   │    (REST 原样 → MCP 工具映射)        │
│  • Prompt MCP (模板中心)       │   │  • 项目4 数据 / 项目5 素材 / 项目8 微调│
└───────────────────────────────┘   └───────────────────────────────────┘
```

**分层职责**
- **调用方**：只认 Gateway 一个地址 + 一把 API Key，不再持有任何下游 client。
- **Gateway**：纯治理与转发，不含业务逻辑（无状态，可水平扩展）。
- **下游 MCP Server**：公共能力（LLM/RAG/Memory/Prompt）+ 业务 Agent 封装，各自独立部署、独立扩缩。

---

## 3. Gateway 核心组件

### 3.1 Service Registry（服务注册中心）

下游 MCP Server 启动时向 Gateway 注册（或 Gateway 配置式拉起），记录元数据；Gateway 据此构建**统一工具目录**。

```python
# 注册项（概念示意）
ServiceEntry = {
  "service_id": "project2_social",
  "project_no": "项目2",
  "transport": "streamable_http",          # streamable_http | sse | rest_bridge
  "url": "http://project2-mcp:9002/mcp",
  "owner_pipeline": "SOCIAL_MARKETING",
  "tools": [ {"name": "start_workflow", "schema": {...}},
             {"name": "resume_workflow", "schema": {...}} ],
  "prompts": ["xhs_topic_v2"],
  "health": "healthy",
  "auth_required": True,
  "registered_at": "...",
}
```

- **服务发现**：调用方问 Gateway「自媒体线有哪些工具」，Gateway 返回过滤后的子集（带权限）。
- **健康探活**：定时 `tools/list` 探测，失败标记 `unhealthy`，路由自动摘除。
- **命名空间**：工具对外统一为 `项目2.start_workflow`，避免跨服务工具名冲突。

### 3.2 MCP Client Manager（连接池）

维护 Gateway → 下游的 Streamable HTTP 长连接，替代「每次新建 client」：

```python
# 握手一次、长连复用（对比项目9 现状：Project2Client 每次新建 httpx.AsyncClient）
async with streamablehttp_client(url) as (read, write, _):
    async with ClientSession(read, write) as session:
        await session.initialize()                 # 握手一次
        result = await session.call_tool(name, args) # 终身复用
```

- 池化、自动重连、超时控制、401/会话过期重建。
- 对 REST-only 的下游（如项目2 当前形态），Manager 内置 `rest_bridge` 适配器，把 `tools/call` 翻译成 REST 请求。

### 3.3 Router（路由调度层）

解决「30+ 工具不能全塞进 Prompt」的核心组件：

| 路由策略 | 说明 |
| --- | --- |
| **能力路由** | 工具名/能力标签 → 目标 service（`项目2.*` → project2_social） |
| **动态工具加载** | Agent 只声明业务线，Gateway 只下发该线相关工具描述（自媒体线不加载切片工具），省 Context Window 与 token |
| **多模型路由** | LLM Gateway MCP 内部按 `auto/pro/lite` 逻辑名路由到 Endpoint（呼应子项目「简单任务 flash、复杂任务旗舰」） |
| **就近/健康路由** | 同一能力多实例时按健康度与负载选择 |

### 3.4 中间件链（Middleware Chain）

每个请求过一条洋葱链（呼应项目7 原始的「认证→日志→配额→路由」四层，这里扩展为六层）：

```
请求 → ① AuthN 身份认证(API Key/JWT)
     → ② AuthZ 权限校验(租户能否调该 service/tool)
     → ③ Quota & RateLimit 配额与限流(token 预算/QPS)
     → ④ Trace 注入 trace_id + 结构化日志
     → ⑤ Cache 命中即返回(幂等只读工具)
     → ⑥ CircuitBreaker 下游熔断保护
     → 【Router → MCP Client Manager → 下游】
     ← 回填 token usage、扣减配额、记录 metrics
```

### 3.5 Protocol Bridge（协议桥）

| 入口形态 | 出口形态 | 处理 |
| --- | --- | --- |
| REST（项目9 沙箱）| MCP `tools/call` | JSON body → MCP 参数；同步等待结果 |
| MCP（原生 Agent）| MCP `tools/call` | 透传，聚合多下游为一个虚拟 MCP server |
| 下游 SSE 进度流 | REST SSE / MCP `notifications/progress` | 逐 token / 节点事件回传给调用方进度条 |

> 这让「项目2 是 REST、项目7 是 MCP、未来 Agent 可能是裸 LLM」的异构现实，对调用方完全透明——**换实现不换接口**在网关层落地。

---

## 4. 下游 MCP Server 矩阵

### 4.1 公共能力 MCP（沉淀复用，免配一堆 key）

| MCP Server | 暴露工具/能力 | 复用来源 |
| --- | --- | --- |
| **LLM Gateway MCP** | `chat_completion` / `structured_output` / `embedding`；逻辑模型名 → Endpoint 路由、token 回传 | 各子项目的 LLM 调用统一收口 |
| **RAG MCP** | `ingest_document` / `search`；按 `project_id` 划分独立 Collection 物理隔离 | 项目4 数据中台 + 项目6/8 知识库 |
| **Memory MCP** | 会话记忆(`project_id+session_id`) + 用户画像(`user_id` 跨项目共享，`UPSERT` 幂等) | 项目7 Global Memory 需求 |
| **Prompt MCP** | MCP 原生 Prompt 原语，YAML 定义参数，服务端渲染返回 `PromptMessage` | 配置中心抽象 |

### 4.2 业务 Agent MCP（封装接入）

| Agent | 现形态 | 接入方式 | 暴露工具 |
| --- | --- | --- | --- |
| 项目2 自媒体 | LangGraph REST/SSE + JWT | `rest_bridge` 适配 | `start_workflow` / `resume` / `get_state` |
| 项目3 切片 / 项目1 语音 / 项目6 考核 | REST/SSE | `rest_bridge` 适配 | 各自工作流工具 |
| 项目4/5/8 基础设施 | 数据/对象存储/训练触发 | 轻封装为 MCP 工具 | `query` / `browse` / `submit_train` |

> 任一 Agent 升级为原生 MCP server 后，只需把注册项 `transport` 从 `rest_bridge` 改为 `streamable_http`，调用方零感知。

---

## 5. 多租户安全与配额

### 5.1 AuthZ 权限矩阵（按租户 × service）

| 租户(调用方) | LLM MCP | RAG MCP | 项目2 工具 | 项目3 工具 | 微调 MCP |
| --- | --- | --- | --- | --- | --- |
| 沙箱·自媒体员工 | ✅ | ✅(本线 Collection) | ✅ | ❌ | ❌ |
| 沙箱·语音员工 | ✅ | ✅(本线) | ❌ | ❌ | ✅(需老板确认) |
| 沙箱·老板 | ✅ | ✅(全) | 🔒只读 | 🔒只读 | ✅ |

- 每个调用方一把 **API Key → tenant**；越权调用在中间件 ② 直接 403。
- 与项目9 的「员工业务线隔离」天然对齐：沙箱员工身份 → Gateway 租户 → 可见工具子集。

### 5.2 配额与限流

- **Token 配额**：按 `project_id` 设预算，每次调用回填 usage 后扣减，超额拒绝（防某实验项目刷爆额度）。
- **限流**：QPS 级 RateLimit（呼应子项目 SlowAPI）+ 下游 CircuitBreaker（连续失败熔断 + 半开探测 + 降级 mock）。

---

## 6. 可观测性

- **trace_id 贯穿**：Gateway ingress 生成 `trace_id`，经 MCP `_meta` 字段 / HTTP Header 透传到下游，下游日志带同一 id。
- **按链路聚合**：`用户 → 调用方 Agent → Gateway → MCP Server → LLM` 全链路可还原（呼应项目7「为什么这通电话延迟 3 秒 / 哪个 MCP 最费钱」）。
- **指标大盘**：各 service QPS / p95 延迟 / Cache 命中率 / token / 成本、在线健康度；可接 LangSmith。
- **回灌项目9**：沙箱的 `mcp_bus` agent 从「mock topology」升级为**真实读取 Gateway Registry/Metrics**——topology 来自注册中心，health 来自探活，不再是假数据。

---

## 7. 数据模型（Gateway 侧）

```
ServiceEntry   : service_id, project_no, transport, url, tools[], prompts[],
                 owner_pipeline, health, auth_required, registered_at
Tenant         : tenant_id, api_key_hash, display_name, bound_pipeline,
                 token_budget, used_tokens, qps_limit
ToolGrant      : tenant_id, service_id, tool_name, mode(rw/readonly/deny)
CallRecord     : trace_id, tenant_id, service_id, tool, in_tokens, out_tokens,
                 latency_ms, status, ts          # 计量+审计+大盘数据源
SessionPool    : service_id, conn_state, last_ping, reconnect_count
```

---

## 8. 接口设计

### 8.1 Gateway 治理/REST 入口（给沙箱等 REST 调用方）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/registry/register` | 下游 MCP Server 注册 |
| GET | `/registry/services` | 服务/工具目录（按租户过滤） |
| GET | `/me/tools?pipeline=` | 动态返回当前租户可用工具子集 |
| POST | `/call` | 统一工具调用：`{service, tool, args, trace_id}` |
| GET | `/call/stream` | SSE：透传下游逐 token / 进度事件 |
| GET | `/health` / `/metrics` | 健康与大盘 |

### 8.2 MCP 原生入口（给 MCP Agent）

Gateway 自身即一个**聚合 MCP Server**：`tools/list` 返回租户可见的全量虚拟工具，`tools/call` 按命名空间路由到下游。

---

## 9. 与项目9 沙箱的集成改造

**核心：用一个 `GatewayClient` 替换现有的 `Project2Client` + 每 Agent 的 `EXTERNAL_ENDPOINTS`。**

| 改造点 | 演进前 | 演进后 |
| --- | --- | --- |
| 接入层 | `clients/project2_client.py` 专用 | `clients/gateway_client.py` 唯一 |
| 端点配置 | `agents.py` 每 Agent 一份 url/auth | 只配 1 个 `GATEWAY_URL` + `API_KEY` |
| 动作映射 | `action_map` 散在沙箱 | Gateway 工具目录统一声明 |
| Token 记账 | 各 client 自己取 `node_metrics` | Gateway `CallRecord` 统一回填 |
| 进度 | 沙箱自己轮询项目2 `state` | Gateway SSE 透传节点事件 |
| 新增 Agent | 写新 client + 验收 | Gateway 注册一条 + 一张工具映射 |

```python
# 沙箱侧：所有 Agent 动作统一走网关（概念示意）
result = await gateway.call(
    service="项目2",            # 路由目标
    tool="start_workflow",
    args={"topic_direction": subject},
    tenant=employee.api_key,    # 携带租户身份 → AuthZ + 配额
    trace_id=task.trace_id,     # 全链路追踪
)
# 返回统一结构：{output, usage:{in,out}, status} —— 编排层对协议彻底无感
```

> 项目9 的「隔离/熔断/进度/token/闸口/日终」编排逻辑**完全不动**，只把「出口」从点对点 client 换成网关——这正是「换实现不换接口」的最终验证。

---

## 10. 调用时序（自媒体线一次启动）

```
沙箱员工点"启动工作流"
  → 沙箱 GatewayClient POST /call {service:项目2, tool:start_workflow, tenant, trace_id}
      → Gateway ① AuthN ② AuthZ(自媒体租户可调项目2) ③ Quota 校验
                ④ 注入 trace_id ⑤ Cache miss ⑥ CB closed
      → Router 解析 项目2.start_workflow → project2_social
      → MCP Client Manager 复用长连 → rest_bridge → 项目2 /workflow/start
  ← 项目2 返回 {thread_id, topics, node_metrics}
      → Gateway 回填 usage、扣配额、写 CallRecord(trace_id)
  ← 沙箱拿到统一结构 → 进度条推进 + token 记账
  (人工选题/审稿仍跳转项目2 前端；Gateway SSE 透传写稿逐 token 到沙箱控制台)
```

---

## 11. 部署拓扑

```
                       ┌─ LLM Gateway MCP ─┐
   [调用方] ─▶ [MCP Gateway] ─┼─ RAG MCP ────────┤  各自独立容器/SAE
              (无状态·多副本) ├─ Memory MCP ─────┤  独立扩缩·灰度
                              ├─ Prompt MCP ─────┤
                              └─ 业务 Agent MCP ─┘
```

- Gateway **无状态**（配额/计量落 Redis/PG），可水平扩容；前置 CLB + HTTPS。
- 下游各服务独立镜像、按依赖拓扑分层发布（公共 MCP → Gateway → 业务 Agent）。
- SIGTERM 优雅终止保证在途请求不丢。

---

## 12. 实施路线

```
P1 注册中心 + MCP Client Manager（连接池/重连）
P2 协议桥(REST⇄MCP) + 路由(命名空间/动态工具加载)
P3 中间件链(AuthN/AuthZ/Quota/Trace/Cache/CB)
P4 公共能力 MCP 落地(LLM/RAG/Memory/Prompt)
P5 项目2 经 rest_bridge 接入，沙箱 GatewayClient 替换 Project2Client
P6 项目1/3/6 接入 + mcp_bus 回灌真实 Registry/Metrics
P7 配额计量大盘 + LangSmith 链路 + docker-compose 一键编排
```

---

## 13. 简历表述（演进后可写）

1. 将「Agent 集群」演进为**真正的 MCP Gateway**：统一 REST/MCP 双协议入口，作为 N 个调用方 × M 个 Agent 的**唯一收口**，把 N×M 点对点连接收敛为星型治理，新增 Agent 仅需注册一条 + 一张工具映射。
2. 设计 **MCP Client Manager 连接池 + Service Registry 服务发现**，基于 Streamable HTTP 长连复用（握手一次终身复用）替代每调用新建连接，支持健康探活、自动重连与命名空间隔离。
3. 落地**六层中间件治理链**（AuthN→AuthZ→Quota/RateLimit→Trace→Cache→CircuitBreaker），实现按项目维度的多租户鉴权、token 配额与下游熔断降级，杜绝越权与额度击穿。
4. 实现**动态工具加载路由**，按 Agent 业务线只下发相关工具描述，解决 30+ 工具塞满 Context Window 的问题，显著降低 Prompt token 成本。
5. 沉淀 **LLM/RAG/Memory/Prompt 四大公共能力 MCP Server**（多模型路由、多租户知识库物理隔离、会话+跨项目用户画像、Prompt 模板中心），各业务 Agent 即插即用、免配多套密钥。
6. 建立 **trace_id 全链路可观测**，贯穿「调用方→Gateway→MCP Server→LLM」，按链路聚合延迟/token/成本大盘，问题定位从小时级压缩至分钟级。

---

## 14. 关键词

`MCP` · `MCP Gateway` · `Streamable HTTP` · `Protocol Bridge` · `Service Registry` · `Service Discovery` · `Dynamic Tool Loading` · `Middleware Chain` · `Multi-tenant` · `AuthZ` · `Quota/RateLimit` · `CircuitBreaker` · `trace_id 全链路` · `LLM Gateway` · `RAG/Memory/Prompt MCP` · `换实现不换接口`
