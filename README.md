# Workbuddy 智能沙箱调度引擎 (项目9：生态沙箱 Agent)

按 [`ARCHITECTURE.md`](./ARCHITECTURE.md) 实现的 Python 系统：将 8 个子项目解耦归流至 3 条纵向高并发流水线，统一调度并以「批处理集中决策看板」交付人类决策。

## 技术栈
- **FastAPI** — 批处理看板 REST 接口 + 托管前端
- **asyncio** — 多线程隔离 / 高并发流水线（Semaphore 阈值熔断）
- **Pydantic v2** — 领域模型
- **单页 HTML 看板** — 原生 JS + fetch，工业终端美学，由后端同源托管

## 目录结构
```
sandbox/
  models.py          # 领域模型：SandboxTask / 状态机 / 风险等级 / 敏感节点 + v3.0 角色/Agent/Token
  infrastructure.py  # 基础设施 mock：项目7 MCP / 项目4 数据中台 / 项目5 素材中心 / 项目8 微调 (§3)
  pipelines.py       # 三大业务线 SOP 链条 (§4)
  conductor.py       # 调度大脑：多线程隔离 + 阈值熔断 + Human-in-the-Loop (§2/§6)
  dashboard.py       # 批处理看板聚合：安全区 / 敏感报警区 (§7)
  agents.py          # v3.0 8 个 agent 注册表 + 动作 token 成本 + 三线 SOP 定义
  workbench.py       # v3.0 员工工作台服务：登录/隔离/agent动作/token记账/日终统计
  app.py             # FastAPI 入口（托管前端 + REST API）
  demo.py            # 端到端演示（不依赖 HTTP）
  static/
    index.html       # 老板看板：并发概览 + 待决批次 + 员工在岗 + 日终报表
    workbench.html   # v3.0 员工工作台：登录 + SOP步进器 + agent操作台 + 我的今日
```

## v3.0 多角色工作台

按 [`REQUIREMENTS.md`](./REQUIREMENTS.md) 扩展：员工只负责自己的业务线、可下钻 agent 内部操作、看本线 SOP 进度、日终统计工作量与 token；看板留给老板只读 + 决策。

| 视角 | 入口 | 说明 |
| --- | --- | --- |
| 员工工作台 | http://127.0.0.1:8077/workbench | 下拉选员工 → 进入本线，点 agent 卡片下钻操作台干活 |
| 老板看板 | http://127.0.0.1:8077/ | 全局并发 + 待决批次 + 员工在岗视图 + 日终报表 |

**mock 账号**：`emp_social`（自媒体线）· `emp_live`（切片线）· `emp_voice`（语音线）· `boss`（看板）

**闭环**：员工在 agent 操作台执行动作（产生占位产物 + token + SOP 步进）→ 提交到闸口自动挂起 → 老板在看板一键批准/驳回 → 日终一键结算工作量与 token。

## 安装
```bash
pip install -r requirements.txt
```

## 运行

### 1. 端到端演示（最快验证）
```bash
PYTHONUTF8=1 python -m sandbox.demo
```
并发跑 6 个商品 + 12 个主播 + 500 路语音外呼，打印聚合看板与决策结果。

### 2. 启动 REST 服务 + 前端看板
```bash
PYTHONUTF8=1 python -m uvicorn sandbox.app:app --reload --port 8077
```
> Windows 控制台需 `PYTHONUTF8=1` 才能正确显示看板 emoji 与中文。

- **决策看板（前端）**：http://127.0.0.1:8077/
- **API 文档**：http://127.0.0.1:8077/docs

在看板上：左侧下达批量任务（选流水线、填对象、填文案），沙箱并发拉起后，
待决批次自动聚合到右侧，分「🟢 安全通过区 / ⚠️ 敏感报警区 / 🔴 异常挂起区」三态，
点 `一键批准` / `驳回熔断` 完成批处理决策，单个敏感任务可「微调放行」。看板每 4 秒自动刷新。

## 核心接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 启动元指令 |
| GET | `/briefing` | 沙箱运行简报（基础设施健康） |
| POST | `/batches` | 下达批量任务指令（多线程隔离并发） |
| GET | `/board` | 中央看板：概览 + 全部待决批次 |
| GET | `/board/overview` | 运行中流水线并发概览 |
| GET | `/batches/{id}?wait=true` | 单批次决策看板（JSON） |
| GET | `/batches/{id}/text` | 文字版批处理看板 |
| POST | `/decisions` | 人类批处理决策（一键批准 / 驳回熔断） |

### 调用示例
```bash
# 1. 提交批量营销任务（每个商品一个独立线程）
curl -X POST http://127.0.0.1:8077/batches -H "Content-Type: application/json" \
  -d '{"pipeline":"Pipeline_Social_Marketing","subjects":["iPad","MacBook","iPhone"]}'

# 2. 查看聚合看板（wait=true 等所有线程跑到闸口）
curl "http://127.0.0.1:8077/batches/<batch_id>?wait=true"

# 3. 一键批准安全区 + 驳回熔断敏感区
curl -X POST http://127.0.0.1:8077/decisions -H "Content-Type: application/json" \
  -d '{"batch_id":"<batch_id>","approve_safe":true,"reject_sensitive":true}'
```

## 架构铁律落地

| 架构要求 | 实现 |
| --- | --- |
| 多线程隔离 (§6.1) | 每个对象一个独立 `asyncio.Task`，单线程报错 `FAILED` 不阻塞其他 |
| 阈值熔断 (§6.2) | 每条业务线 `asyncio.Semaphore` 限并发（社媒30/切片12/语音200），超出排队 |
| 低风险免打扰 | 中间步骤静默执行，仅在闸口聚合 |
| 敏感节点挂起 (§6.3) | 资金扣减 / 批量群发 / 合规报警 → `flag_sensitive` 挂起待决 |
| 拒绝散点打扰 | `DashboardService` 聚合成批次表格，安全区 / 敏感报警区一次性呈递 |
| Human-in-the-Loop | `/decisions` 一键批准安全、驳回熔断敏感、人工微调后单独放行 |

## 业务线对应

| 业务线 | 组件链路 | 闸口前 SOP |
| --- | --- | --- |
| 全网自媒体营销 | 项目2 → 项目5 → 项目4 | 提取趋势 → RAG → 生图生视频 → 打标入库 → [闸口] |
| 直播切片分发 | 项目3 → 项目5 → 项目4 | 取录像 → 挑高光切片加字幕 → 回传 → [闸口] |
| AI语音外呼考核 | 项目1 → 项目6 → 项目8 | 外呼 → 文本入RAG → 质检打分 → 提取SFT/DPO → [闸口] |
