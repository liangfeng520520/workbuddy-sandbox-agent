# 单 Agent 接入设计文档（项目2 自媒体 Agent · REST/SSE 透传版）

> 项目9：生态沙箱 Agent — Agent 接入 · 第一阶段
> 切片目标：把 **项目2 小红书运营 Agent** 接入沙箱,跑通"启动→实时进度→透传人工交互→产物回收→token 记账"整条链路
> 版本：v3.2-slice（REST/SSE 实测版,取代此前 MCP 草案）　|　文档日期：2026-06-18

---

## 0. 重要修正：项目2 不是 MCP Server

读取项目2 真实代码（`D:\java练手项目\项目2_小红书运营agent\graph_xiaohongshu`）后确认,它的形态与早前 MCP 草案不符,本文档据实重写：

| 维度 | 早前假设(MCP) | 项目2 真实情况 |
| --- | --- | --- |
| 协议 | MCP server + `tools/call` | **FastAPI REST + SSE** |
| 工具粒度 | 6 个细粒度 tool | **一条 LangGraph 工作流**,5 个节点 |
| 实时进度 | MCP `notifications/progress` | **SSE 事件流**（`astream_events`,原生支持逐 token） |
| 鉴权 | 无 | **JWT Bearer**（先登录拿 token） |
| 人工节点 | 沙箱闸口 | agent **自带** `interrupt()`：人工选题 + 人工审稿 |
| 持久化 | 无状态 | **PostgreSQL** checkpointer + 用户表 |

**接入定位（已确认）：透传模式**——沙箱负责*发起*工作流、*观测*进度、*回收*产物与 token；选题/审稿两个人工交互**跳转到项目2 自己的 Vue 前端**完成,沙箱只做只读监控与进度展示。

---

## 1. 项目2 真实接口契约（实测自源码）

**Base URL**：`http://localhost:8000`　**路由前缀**：`/api/v1`

### 1.1 鉴权
| 接口 | 方法 | 入参 | 出参 |
| --- | --- | --- | --- |
| `/api/v1/auth/login` | POST | `{username, password}` | `{access_token, token_type}` |
| `/api/v1/auth/me` | GET | Bearer token | `{id, username}` |

后续所有 workflow 接口都需 `Authorization: Bearer <access_token>`。

### 1.2 工作流（核心）
| 接口 | 方法 | 作用 | 关键出参 |
| --- | --- | --- | --- |
| `/api/v1/workflow/start` | POST | 启动,跑到选题中断 | `thread_id` · `generated_topics[5]` · `interrupt_info` · `node_metrics[]` |
| `/api/v1/workflow/stream/resume/{thread_id}` | POST | **SSE**,选题/驳回后流式生成文章 | 事件流(见 §3) |
| `/api/v1/workflow/resume/{thread_id}` | POST | 非流式恢复(approve 审稿用) | `is_completed` · `result` · `interrupt_info` |
| `/api/v1/workflow/state/{thread_id}` | GET | 状态快照(轮询进度用) | `status` · `next_nodes` · `node_metrics[]` · `interrupt_info` |
| `/api/v1/workflow/threads` | GET | 线程列表 | `threads[]` |

### 1.3 工作流节点与状态机
```
START → topic_selection(选题子图) → write_draft(写稿)
      → human_review[interrupt:审稿] → (approve) extract_visuals → generate_images → END
                                     → (reject)  回到 write_draft 重写
```
状态字段（`AgentState`）：`topic_direction / generated_topics / selected_topic / article_content / review_status / revision_count / visual_points / image_urls / status / node_metrics`。

### 1.4 两个强制人工中断（interrupt）
| 中断点 | `action_required` | 恢复 action | 恢复数据 |
| --- | --- | --- | --- |
| 选题 | `select_topic` | `select_topic` | `{selected_topic}` |
| 审稿 | `review` | `approve` / `reject` | reject 带 `{feedback}` |

---

## 2. 接入架构（透传模式）

```
┌──────────────────────────────────────────────────────────┐
│                 沙箱调度引擎 (项目9)                         │
│  WorkbenchSvc ──▶ Project2Client(REST/SSE) ──┐             │
│       │                                       │ ① 启动/轮询/回收 │
│       │  ② 进度条 sop_step / token 记账         │             │
└───────┼───────────────────────────────────────┼───────────┘
        │                                       │ Authorization: Bearer
        │ ③ 人工交互"去项目2操作"按钮              ▼
        │                          ┌──────────────────────────┐
        ▼                          │  项目2 LangGraph Agent     │
   员工工作台 ─── 新标签页打开 ────▶│  :8000 REST + SSE + JWT    │
   (透传跳转)                       │  选题/审稿在它自己的 Vue 前端│
                                   └──────────────────────────┘
```

**职责划分**
- **沙箱**：发起 `start`、轮询 `state` 驱动进度条、回收最终 `result`（文章+配图）与 `node_metrics`（token）、提供"去项目2 完成选题/审稿"的透传入口。
- **项目2**：自己的 Vue 前端承载选题、审稿这两个人工交互（沙箱不复刻）。

---

## 3. 实时进度方案（SSE 事件 → 进度条）

项目2 的 `stream/resume` 原生提供逐 token 流,正好驱动沙箱 §11 的进度条——数据源从"MCP progress"换成"SSE 事件"。

### 3.1 SSE 事件类型（实测）
| 事件 | 含义 | 沙箱用途 |
| --- | --- | --- |
| `start` | 流开始 | 进度条进入"写稿中" |
| `llm_start` | LLM 开始 | 节点高亮 |
| `llm_token` | **逐字输出文章** | 操作台控制台实时打字回显 |
| `llm_end` | LLM 结束,带 `usage` | **真实 token 记账** |
| `done` | 阶段完成,带 `values`/`interrupt_info` | 推进 sop_step,判断是否到下一中断 |
| `error` | 出错 | 任务转 FAILED（不阻塞其他线程） |

### 3.2 节点 → 沙箱 SOP 映射表
沙箱 social 线 SOP 6 步 ←→ 项目2 5 节点：

| 沙箱 SOP 节点 | 项目2 节点/事件 | 进度来源 |
| --- | --- | --- |
| ① 提取趋势 | `topic_selection` 完成 | start 返回 generated_topics |
| ② RAG增强/选题 | 人工 `select_topic`（透传项目2） | resume select_topic |
| ③ 生图生视频→写稿 | `write_draft`（SSE llm_token 流） | llm_token / llm_end |
| ④ 打标入库→审稿 | 人工 `review`（透传项目2） | interrupt_info |
| ⑤ [闸口]人审→配图 | `extract_visuals`+`generate_images` | done values.image_urls |
| ⑥ 多渠道分发 | 老板看板闸口（沙箱侧） | 沙箱决策 |

> 进度来源有三类：start 返回、SSE 事件、state 轮询。沙箱统一把它们折算成 `task.sop_step`（`max()` 单调推进,见 §6 一致性）。

### 3.3 进度刷新方式（透传模式下的轻量做法）
- 透传场景中,人工交互发生在项目2 前端,沙箱**主驱动靠轮询 `GET /state/{thread_id}`**（已有"我的任务"轮询机制,进行中调到 1~2s）。
- `state` 返回的 `next_nodes` + `status` + `node_metrics` 足以驱动进度条与 token 累计,无需沙箱自己接 SSE（SSE 由项目2 前端消费,沙箱只读结果态）。

---

## 4. 需要新增/改动的点（落到现有代码）

### 4.1 新增 `sandbox/clients/project2_client.py`（REST/SSE 客户端）
封装项目2 的真实接口,职责：
- `login()` 缓存 JWT（按沙箱员工 → 项目2 账号映射）
- `start(topic_direction) -> {thread_id, topics, metrics}`
- `get_state(thread_id) -> 状态快照`
- `frontend_url(thread_id) -> 项目2 前端深链`（透传跳转用）
- 失败/超时抛异常,交上层 `try/except`。

### 4.2 `agents.py` — social_agent 增加"接入端点"配置（新增,不破坏）
```python
# 概念示意（非最终代码）
EXTERNAL_ENDPOINTS = {
  "social_agent": {
    "kind": "rest_langgraph",
    "base_url": "http://localhost:8000",
    "api_prefix": "/api/v1",
    "frontend_url": "http://localhost:5173",   # 项目2 Vue 前端,透传目标
    "auth": {"username": "<沙箱配>", "password": "<沙箱配>"},
    # 沙箱动作 → 项目2 调用
    "action_map": {
      "fetch_trend":   {"call": "start",  "field": "generated_topics"},  # 启动=选题
      "gen_copy":      {"call": "passthrough", "to": "select_topic"},     # 透传选题→写稿
      "submit_assets": {"call": "passthrough", "to": "review"},           # 透传审稿
    },
  },
}
```

### 4.3 `workbench.py` — `run_action` 真实化（两处）
1. **改为 `async`**：REST/SSE 有网络延迟。连带 `app.py` 路由 `await`。
2. **`_mock_output` → `_call_project2`**：
   - `fetch_trend` → 调 `start`,返回真实 5 个选题填入 `preview`。
   - 需要人工的动作（选题/审稿）→ 返回**透传链接**：`{ "type":"redirect", "url": frontend_url(thread_id) }`,工作台显示"去项目2 完成此步 →"按钮。
   - 调用失败 → 兜底回 mock,保证演示不中断（灰度期）。

### 4.4 Token 记账真实化
- `node_metrics[].total_tokens` 是项目2 **每节点真实 usage**,直接累加进 `TokenRecord`，替换 `agents.py` 的估算值；缺失时估算兜底。
- `TokenRecord` 结构不变。

### 4.5 透传跳转（前端 `workbench.html`）
- agent 操作台新增一类"透传卡片"：当动作返回 `type:redirect`,渲染醒目按钮 `🔗 去项目2 完成选题/审稿`,`window.open(url)` 新标签打开。
- 员工在项目2 前端完成后回到沙箱,轮询自动拉到新状态,进度条前进。

---

## 5. 失败语义与隔离

| 关注点 | 现有能力 | 切片要补 |
| --- | --- | --- |
| 单 agent 报错不阻塞其他 | ✅ conductor 已有 try/except → FAILED | run_action 异步路径包 try |
| 超时 | ❌ | httpx client 设 timeout,超时转 FAILED |
| 业务线隔离 | ✅ `_require_employee` | 沙箱员工 → 项目2 账号映射,thread_id 带项目2 user 前缀,天然隔离 |
| JWT 过期 | ❌ | client 缓存 token + 401 自动重登 |
| 项目2 未启动 | ❌ | 连接失败 → 降级 mock + 看板提示"项目2 离线" |

---

## 6. 一致性约束

- **sop_step 单调不回退**：轮询/事件乱序时用 `max()` 合并。
- **驳回会回退节点**：项目2 reject 会从审稿回到写稿。沙箱进度条对此特殊处理——审稿驳回时 sop_step 允许回到"写稿"并标记 `revision_count`，这是业务语义上的合法回退（与上一条不冲突：禁止的是同一次推进的乱序回退,不是业务重做）。
- **最终产物以 `result`/`state` 为准**：SSE 逐 token 是过程态,`done.values` 的 `article_content`/`image_urls` 才是权威产物。
- **token 去重**：以 `node_metrics` 的节点级 total 为准,不与 SSE 的 llm_end usage 重复累加。

---

## 7. 前置条件（开工前必须就绪）

> 你已确认"能跑但要配置"。接入联调前,项目2 必须能独立启动：

1. **PostgreSQL 就绪**：`aicontent` 库可连（`config.py` 默认 `localhost:5432`）。
2. **`.env` 配置**：复制 `.env.example`,填 `database_url` / `postgres_uri` / LLM key / `jwt_secret_key`。
3. **建账号**：`POST /api/v1/auth/register` 建一个沙箱专用账号（供 client 登录）。
4. **启动验证**：`uvicorn app.main:app --port 8000`,访问 `/health` 返回 healthy,`/docs` 可见。
5. **前端就绪**（透传用）：项目2 Vue 前端可访问（默认 Vite `:5173`），用于承载选题/审稿。

任一不满足,接入层先按 §4 写好 + mock 兜底,环境 OK 后再联调。

---

## 8. 实施步骤

| 步 | 动作 | 产出 | 依赖 |
| --- | --- | --- | --- |
| 1 | 项目2 按 §7 独立启动并验证 | 可联调环境 | PG/LLM key |
| 2 | 新增 `project2_client.py`（login/start/state/frontend_url） | REST 客户端 | 步1 |
| 3 | `agents.py` 加 `EXTERNAL_ENDPOINTS[social_agent]` | 端点映射 | — |
| 4 | `workbench.run_action` 转 async + `_call_project2` + 透传返回 | 真实调用 | 步2 |
| 5 | `app.py` 对应路由改 await | 链路打通 | 步4 |
| 6 | `workbench.html` 加透传按钮 + 进度轮询提速 | 前端透传 | 步4 |
| 7 | token 记账接 `node_metrics` | 真实计量 | 步4 |
| 8 | 加超时/401/离线兜底 | 灰度安全 | — |
| 9 | 按 §10 验收,浏览器实测 | 切片完成 | 全部 |

---

## 9. 接口零改动清单（不受影响）

- `models.py` 领域模型（SandboxTask / TokenRecord / AgentDef 结构）
- `conductor.py` 调度大脑（多线程隔离 / 熔断 / 决策）
- `dashboard.py` 看板聚合、SOP 步进引擎、日终统计逻辑
- 老板看板 `index.html`、8 个 REST 接口 URL 语义
- 其余 7 个 agent（本切片只动 social_agent 一条）

---

## 10. 验收标准

在员工工作台（`emp_social`）：

1. ✅ 点「拉取趋势」→ 实际调项目2 `/workflow/start`,控制台回显**真实生成的 5 个选题**
2. ✅ 点「生成文案」→ 弹出**透传按钮**,点击新标签打开项目2 前端完成选题→写稿
3. ✅ 回到沙箱,轮询自动拉到新状态,**进度条前进到"写稿/审稿"节点**
4. ✅ 项目2 审稿通过后,沙箱回收**真实文章 + 配图 URL** 填入任务产物
5. ✅ token 记账显示项目2 `node_metrics` 的**真实 usage**（非估算值）
6. ✅ 任务跑到沙箱闸口,老板看板可一键批准/驳回分发
7. ✅ 日终结算把真实 token 计入报表
8. ✅ 项目2 离线时,该任务降级提示"项目2 离线",**其他线/任务不受影响**
9. ✅ 审稿驳回时,沙箱进度条正确回退到"写稿"并显示 `revision_count`

---

## 11. 切片成功后的横向复制

social_agent 跑通后,其余 agent 视各自真实形态接入：
- 若也是 **LangGraph/REST** → 复用 `project2_client` 模式,加 endpoint 映射即可。
- 若是 **MCP server** → 另起 `mcp_client`（保留早前草案思路）。
- 若是 **裸 LLM/脚本** → 直接函数调用。

**关键收获**：沙箱编排层（隔离/熔断/进度条/token/闸口/日终）对接入协议**完全无感**,新增 agent ≈ 一个 client 适配器 + 一张动作映射表 + 一次验收。这是"换实现不换接口"原则在异构 agent 场景下的最终验证。
