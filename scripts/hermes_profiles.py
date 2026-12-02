#!/usr/bin/env python3
"""为每个原理图项目生成独立的 Hermes profile，并写出「项目 → profile」路由表。

为什么需要：Hermes 不允许在单次 run 请求里改 MCP 的项目绑定，只能按 profile 路由
（/p/<profile>/v1/...）。每个 profile 持有自己的 MCP 子进程，SCHEMATIC_PROJECT_ID 固定为该项目。

做法：以现有 schematic profile 为模板，只改 config.yaml 里 MCP 的 SCHEMATIC_PROJECT_ID；
复制模型/网关密钥（.env）与系统提示（SOUL.md），不复制会话、状态库和缓存。
`legacy` 直接复用现有 schematic profile，不新建。

用法（以 caros 身份运行，不需要 sudo）：
    .venv/bin/python scripts/hermes_profiles.py                 # 预览，不写任何文件
    .venv/bin/python scripts/hermes_profiles.py --apply         # 生成 profile + 路由表 + 写 .env
    .venv/bin/python scripts/hermes_profiles.py --projects HW7.0 beet7_acceptance

不打印任何密钥。已有同名 profile 且绑定的是别的项目时拒绝覆盖。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
HERMES_HOME = Path(os.getenv("HERMES_HOME", "/data/hermes"))
SOURCE_PROFILE = os.getenv("HERMES_SOURCE_PROFILE", "schematic")
ROUTES_FILE = ROOT / "config" / "hermes_project_routes.json"
ENV_FILE = ROOT / "hardware_ai_expert" / ".env"
# 只搬配置与提示；会话/状态/缓存属于模板 profile 自己
COPY_FILES = (".env", "SOUL.md", "profile.yaml")
COPY_DIRS = ("skills",)
SKIP_PROJECTS = {"default", "all", "*"}


def profile_name(project: str, taken: dict[str, str]) -> str:
    name = "schematic-" + re.sub(r"[^A-Za-z0-9_-]", "_", project)[:40]
    if name in taken or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        # 极少走到：清洗后重名时退到内容哈希（hash() 每个进程带随机盐，不能用）
        name = "schematic-" + hashlib.sha1(project.encode()).hexdigest()[:12]
    return name


def rebind(config_text: str, project: str) -> str:
    """只改 mcp_servers.schematic.env.SCHEMATIC_PROJECT_ID 这一行，其余字节不动（保留注释与顺序）。"""
    lines = config_text.splitlines(keepends=True)
    hits = [i for i, line in enumerate(lines)
            if re.match(r"^\s*SCHEMATIC_PROJECT_ID\s*:", line)]
    if len(hits) != 1:
        raise SystemExit(f"模板 config.yaml 里 SCHEMATIC_PROJECT_ID 应恰好出现一次，实际 {len(hits)} 次")
    i = hits[0]
    indent = re.match(r"^(\s*)", lines[i]).group(1)
    lines[i] = f"{indent}SCHEMATIC_PROJECT_ID: {project}\n"
    out = "".join(lines)
    data = yaml.safe_load(out)
    got = (data.get("mcp_servers") or {}).get("schematic", {}).get("env", {}).get("SCHEMATIC_PROJECT_ID")
    if got != project:
        raise SystemExit(f"改写后校验失败：MCP 绑定为 {got!r}，期望 {project!r}")
    return out


def projects_from_graph() -> list[str]:
    sys.path.insert(0, str(ROOT / "hardware_ai_expert"))
    from agent_system.graph_tools import list_projects
    return [p for p in list_projects() if p not in SKIP_PROJECTS]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="真正写入；缺省只预览")
    ap.add_argument("--projects", nargs="*", help="要配置的项目；缺省取图数据库里的全部具体项目")
    ap.add_argument("--source", default=SOURCE_PROFILE)
    ap.add_argument("--routes-file", default=str(ROUTES_FILE), help="路由表输出位置（默认 config/hermes_project_routes.json）")
    ap.add_argument("--env-file", default=str(ENV_FILE), help="写入 HERMES_PROJECT_ROUTES_FILE 的 .env（默认本项目 .env）")
    args = ap.parse_args()
    routes_file = Path(args.routes_file)
    env_file = Path(args.env_file)

    source = HERMES_HOME / "profiles" / args.source
    if not (source / "config.yaml").is_file():
        print(f"找不到模板 profile：{source}", file=sys.stderr)
        return 2
    projects = args.projects or projects_from_graph()
    if not projects:
        print("没有可配置的项目", file=sys.stderr)
        return 2

    existing = {}
    routes_path = routes_file if routes_file.is_file() else None
    if routes_path:
        existing = json.loads(routes_path.read_text(encoding="utf-8"))

    config_text = (source / "config.yaml").read_text(encoding="utf-8")
    source_bound = ((yaml.safe_load(config_text).get("mcp_servers") or {})
                    .get("schematic", {}).get("env", {}).get("SCHEMATIC_PROJECT_ID"))
    taken = set(p.name for p in (HERMES_HOME / "profiles").iterdir() if p.is_dir())
    plan: dict[str, str] = {}
    actions: list[tuple[str, str, Path]] = []
    for project in projects:
        if project == source_bound:
            # 模板 profile 的 MCP 本来就绑定这个项目，直接复用，不新建
            plan[project] = args.source
            actions.append((project, "复用现有 profile", source))
            continue
        name = profile_name(project, plan)
        target = HERMES_HOME / "profiles" / name
        bound = None
        if (target / "config.yaml").is_file():
            data = yaml.safe_load((target / "config.yaml").read_text(encoding="utf-8"))
            bound = (data.get("mcp_servers") or {}).get("schematic", {}).get("env", {}).get("SCHEMATIC_PROJECT_ID")
            if bound != project:
                print(f"拒绝：profile {name} 已存在且绑定的是 {bound!r}，不是 {project!r}", file=sys.stderr)
                return 3
        plan[project] = name
        taken.add(name)
        actions.append((project, "已存在，仅更新绑定" if bound else "新建 profile", target))

    print("路由表：")
    for project in sorted(plan):
        print(f"  {project}  ->  {plan[project]}")
    for project, what, target in actions:
        print(f"  [{what}] {target}")
    print(f"路由文件：{routes_file}")
    print(f"环境变量：HERMES_PROJECT_ROUTES_FILE={routes_file}（写入 {env_file}）")
    if not args.apply:
        print("\n这是预览。确认无误后加 --apply 执行。")
        return 0

    for project, what, target in actions:
        if target == source:
            continue
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        (target / "config.yaml").write_text(rebind(config_text, project), encoding="utf-8")
        os.chmod(target / "config.yaml", 0o600)
        for name in COPY_FILES:
            src = source / name
            if src.is_file():
                shutil.copy2(src, target / name)
                os.chmod(target / name, 0o600)
        for name in COPY_DIRS:
            src = source / name
            if src.is_dir() and not (target / name).exists():
                shutil.copytree(src, target / name)

    # 保留表里已有的其它项目，再并入本次结果
    merged = {**existing, **plan}
    routes_file.parent.mkdir(parents=True, exist_ok=True)
    routes_file.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    line = f"HERMES_PROJECT_ROUTES_FILE={routes_file}"
    env = env_file.read_text(encoding="utf-8") if env_file.is_file() else ""
    if re.search(r"^HERMES_PROJECT_ROUTES_FILE=", env, re.M):
        env_file.write_text(re.sub(r"^HERMES_PROJECT_ROUTES_FILE=.*$", line, env, flags=re.M), encoding="utf-8")
    else:
        env_file.write_text(env.rstrip("\n") + f"\n{line}\n", encoding="utf-8")

    print("\n已完成。还需要：")
    print("  1. 让网关加载新 profile：sudo systemctl restart hermes-gateway-cfa4b284")
    print("  2. 重启 API 读取路由表：sudo systemctl restart schematic-api")
    print("  3. 验证：curl -s http://127.0.0.1:8501/api/v1/agent/health   （projects 应列出全部项目）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
