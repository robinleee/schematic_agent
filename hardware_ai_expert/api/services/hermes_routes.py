"""Hermes 多项目路由：项目 → 独立 profile（各自持有固定绑定该项目的 MCP 子进程）。

Hermes 不允许在单次 run 请求里改 MCP 的项目绑定，只支持按 profile 路由
（``/p/<profile>/v1/...``）。因此这里的映射表是服务端的可信配置，profile 名
永远不取自前端；未配置映射的项目保持拒绝，不会退回到别的项目去查。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[3]
PROFILE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
RESERVED_PROJECTS = {"default", "all", "*"}


class RouteConfigError(RuntimeError):
    """映射文件缺失或内容非法；此时必须拒绝请求而不是猜一个 profile。"""


def routes() -> Optional[Dict[str, str]]:
    """返回 {project_id: profile}；未配置映射文件时返回 None（单 profile 的旧部署）。"""
    path = os.getenv("HERMES_PROJECT_ROUTES_FILE", "").strip()
    if not path:
        # 允许写在本项目的 .env 里（未导入 graph_tools 的进程也要能读到）
        try:
            from dotenv import load_dotenv
            load_dotenv(ROOT / "hardware_ai_expert" / ".env", override=False)
        except ImportError:
            return None
        path = os.getenv("HERMES_PROJECT_ROUTES_FILE", "").strip()
        if not path:
            return None
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not value:
            raise ValueError("应为非空的 {项目: profile} 映射")
        for project, profile in value.items():
            if (not isinstance(project, str) or not project.strip()
                    or project.strip().lower() in RESERVED_PROJECTS):
                raise ValueError(f"非法项目名: {project!r}")
            if not isinstance(profile, str) or not PROFILE_RE.fullmatch(profile):
                raise ValueError(f"非法 profile 名: {profile!r}")
        if len(set(value.values())) != len(value):
            raise ValueError("不同项目不能共用一个 profile")
        return {k.strip(): v for k, v in value.items()}
    except (OSError, ValueError, TypeError) as exc:
        raise RouteConfigError(
            f"Hermes 项目路由配置无效（{os.path.basename(path)}）：{exc}") from exc


def profile_url(base: str, profile: str) -> str:
    """把 ``.../v1`` 或 ``.../p/<x>/v1`` 改写成 ``.../p/<profile>/v1``。"""
    if not PROFILE_RE.fullmatch(profile or ""):
        raise RouteConfigError(f"非法 profile 名: {profile!r}")
    parsed = urlsplit(base)
    path = re.sub(r"/p/[^/]+/v1$", "/v1", parsed.path.rstrip("/"))
    if not path.endswith("/v1") or parsed.query or parsed.fragment:
        raise RouteConfigError("HERMES_API_BASE 必须以 /v1 结尾")
    return urlunsplit((parsed.scheme, parsed.netloc, f"{path[:-3]}/p/{profile}/v1", "", ""))


def _db_path() -> Path:
    return Path(os.getenv("HERMES_RUN_ROUTES_DB", str(ROOT / "data" / "hermes_run_routes.sqlite")))


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS run_routes ("
        "run_id TEXT PRIMARY KEY, project_id TEXT, conversation TEXT, "
        "base_url TEXT NOT NULL, effort TEXT, created REAL)"
    )
    return conn


def remember_run(run_id: str, project_id: Optional[str], conversation: str,
                 base_url: str, effort: Optional[str] = None) -> None:
    """记住一个 run 属于哪个项目/profile，后续事件流、审批、停止都按它转发。"""
    conn = _connect()
    try:
        with conn:
            existing = conn.execute(
                "SELECT project_id, base_url FROM run_routes WHERE run_id=?", (run_id,)).fetchone()
            if existing and existing != (project_id, base_url):
                raise RuntimeError("Hermes run_id 冲突，拒绝覆盖其他项目的路由")
            conn.execute(
                "INSERT OR REPLACE INTO run_routes VALUES (?,?,?,?,?,?)",
                (run_id, project_id, conversation, base_url, effort, __import__("time").time()))
    finally:
        conn.close()


def lookup_run(run_id: str) -> Dict[str, Any]:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT project_id, conversation, base_url, effort FROM run_routes WHERE run_id=?",
            (run_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return {}
    return {"project_id": row[0], "conversation": row[1],
            "base_url": row[2], "reasoning_effort": row[3]}
