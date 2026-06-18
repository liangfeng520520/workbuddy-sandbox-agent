# 项目2 小红书运营 Agent 客户端适配器 (REST/SSE 透传)
"""
封装项目2 (LangGraph + FastAPI) 的真实接口,供沙箱工作台调用。

接入定位：透传模式
  - 沙箱负责：发起 start、轮询 state 驱动进度条、回收产物与 token
  - 选题/审稿两个人工交互：跳转到项目2 自己的 Vue 前端完成（frontend_url）

设计要点（见 单个agent集成文档.md §4/§5）：
  - JWT 缓存 + 401 自动重登
  - 超时 → 抛异常,由上层转 FAILED
  - 项目2 离线 → 抛 Project2Offline,上层降级 mock
"""
from __future__ import annotations

from typing import Any, Optional

import httpx


class Project2Offline(Exception):
    """项目2 不可达（未启动 / 网络失败）→ 上层降级 mock"""


class Project2Error(Exception):
    """项目2 返回业务错误"""


class Project2Client:
    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        api_prefix: str = "/api/v1",
        frontend_url: str = "http://localhost:5173",
        username: str = "sandbox",
        password: str = "sandbox123",
        timeout: float = 20.0,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.api = api_prefix
        self.frontend = frontend_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self._token: Optional[str] = None

    # ---------- 内部 HTTP ----------
    def _url(self, path: str) -> str:
        return f"{self.base}{self.api}{path}"

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        return h

    async def _request(self, method: str, path: str, *, json: Any = None, _retry: bool = True) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as cli:
                resp = await cli.request(method, self._url(path), json=json, headers=self._headers())
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise Project2Offline(f"项目2 不可达: {e}") from e
        except httpx.HTTPError as e:
            raise Project2Error(f"请求失败: {e}") from e

        if resp.status_code == 401 and _retry:
            # token 过期/缺失 → 重登一次
            await self.login(force=True)
            return await self._request(method, path, json=json, _retry=False)
        if resp.status_code >= 400:
            raise Project2Error(f"HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    # ---------- 鉴权 ----------
    async def login(self, force: bool = False) -> str:
        if self._token and not force:
            return self._token
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as cli:
                resp = await cli.post(
                    self._url("/auth/login"),
                    json={"username": self.username, "password": self.password},
                )
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise Project2Offline(f"项目2 不可达: {e}") from e
        if resp.status_code >= 400:
            raise Project2Error(f"登录失败 HTTP {resp.status_code}: {resp.text[:200]}")
        self._token = resp.json().get("access_token")
        if not self._token:
            raise Project2Error("登录响应缺少 access_token")
        return self._token

    async def health(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0) as cli:
                resp = await cli.get(f"{self.base}/health")
            return resp.status_code == 200
        except httpx.HTTPError:
            return False

    # ---------- 工作流 ----------
    async def start(self, topic_direction: str) -> dict:
        """启动工作流,跑到选题中断。返回 thread_id + 5 个选题 + node_metrics"""
        await self.login()
        data = await self._request("POST", "/workflow/start",
                                   json={"topic_direction": topic_direction})
        return {
            "thread_id": data.get("thread_id"),
            "status": data.get("status"),
            "topics": data.get("generated_topics", []),
            "interrupt_info": data.get("interrupt_info"),
            "node_metrics": data.get("node_metrics", []),
        }

    async def get_state(self, thread_id: str) -> dict:
        """状态快照,用于轮询驱动进度条"""
        await self.login()
        data = await self._request("GET", f"/workflow/state/{thread_id}")
        return {
            "thread_id": thread_id,
            "status": data.get("status"),
            "next_nodes": data.get("next_nodes", []),
            "is_completed": data.get("is_completed", False),
            "interrupt_info": data.get("interrupt_info"),
            "values": data.get("values", {}),
            "node_metrics": data.get("node_metrics", []),
        }

    async def resume(self, thread_id: str, action: str, data: Optional[dict] = None) -> dict:
        """非流式恢复（审稿 approve 等）。选题/驳回的流式生成走项目2 前端。"""
        await self.login()
        return await self._request("POST", f"/workflow/resume/{thread_id}",
                                   json={"action": action, "data": data})

    # ---------- 透传 ----------
    def frontend_url(self, thread_id: Optional[str] = None) -> str:
        """项目2 前端深链,供员工跳转完成选题/审稿"""
        if thread_id:
            return f"{self.frontend}/?thread_id={thread_id}"
        return self.frontend

    @staticmethod
    def sum_tokens(node_metrics: list[dict]) -> int:
        """汇总 node_metrics 的真实 token 总量"""
        return sum(int(m.get("total_tokens", 0)) for m in node_metrics)
