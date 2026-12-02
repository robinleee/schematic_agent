# Hermes 多项目路由（部署说明）

## 为什么这样做

Hermes 不允许在一次 run 请求里改 MCP 子进程的项目绑定，只支持按 profile 路由
（`/p/<profile>/v1/...`）。每个 profile 持有自己的 MCP 子进程，`SCHEMATIC_PROJECT_ID` 固定为该项目。
所以「一个项目一个 profile」，由 API 按 `项目 → profile` 的映射表转发。

隔离边界没有放松：

- 映射表是服务端配置（`HERMES_PROJECT_ROUTES_FILE`），profile 名不取自前端请求。
- 未配置映射的项目返回 409；映射文件非法时整体返回 503。都不会退回到别的项目去查。
- `default`（全库视图）不能用于 Hermes 对话。
- 每个 run 记住自己所属的 profile，事件流、审批、停止、查询都按它转发；记录落盘，API 重启后刷新页面仍能恢复。

## 部署步骤

以 `caros` 身份执行，不需要 sudo（`/data/hermes/profiles` 归 caros 所有）。

```bash
cd /data/schematic_agent
.venv/bin/python scripts/hermes_profiles.py            # 预览：列出将新建/复用哪些 profile
.venv/bin/python scripts/hermes_profiles.py --apply    # 写入 profile、路由表和 .env
sudo systemctl restart hermes-gateway-cfa4b284         # 让网关加载新 profile
sudo systemctl restart schematic-api                   # 让 API 读取路由表
curl -s http://127.0.0.1:8501/api/v1/agent/health       # projects 应列出全部项目
```

脚本行为：

- 以现有 `schematic` profile 为模板，只改 `config.yaml` 里 MCP 的 `SCHEMATIC_PROJECT_ID` 一行。
- 复制 `.env`（模型与网关密钥）、`SOUL.md`、`profile.yaml` 和 `skills/`；不复制会话、状态库、缓存。
- 模板原本绑定的项目（当前是 `legacy`）直接复用 `schematic`，不新建。
- 已有同名 profile 但绑定的是别的项目时拒绝覆盖。
- 路由表写到 `config/hermes_project_routes.json`（不含密钥，可入库）；`HERMES_PROJECT_ROUTES_FILE` 写入 `hardware_ai_expert/.env`。
- 不打印任何密钥。

新增项目导入后，重新执行一次 `--apply` 并重启两个服务即可。

## 验证

1. 打开对话页，切换到未导入数据的项目：Hermes 选项显示「Hermes 不支持此项目」并禁用，实际使用经典引擎。
2. 切换到已配置的项目：Hermes 默认选中。
3. 运行指标（`logs/agent_runs.jsonl`）里每条 Hermes 记录的 `project_id` 应与页面所选项目一致。

## 已知限制

- 每个项目的 MCP 子进程是独立的，项目很多时会按项目数占用内存。
- Hermes 灰度期只绑定一个项目的说法已不适用；`HERMES_BOUND_PROJECT` 仅在未配置路由表时生效。
- 没有数据的项目即使路由通了，审查和诊断也没有结果（例如当前的 `HW7.0`）。
