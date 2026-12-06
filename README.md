> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# `lens_mount_query` — 影视镜头卡口简称查询改写与法兰距词典引擎

面向摄影指导（DP）与器材租赁调度场景的纯 Python 3.11 标准库后端服务：将口语化影视镜头卡口简写检索词与版本化法兰距兼容词典，转化为物理可行的跨卡口转接改写表达式与暗角/干涉禁转拦截单。

## 核心能力与架构

- **M1 `optic_token_scanner`**：多字节 CJK、全角字符、Emoji 与零宽字符（ZWSP）切分与归并，精确保留原文 Unicode 码点与 UTF-8 字节 `[start, end)` 偏移映射。
- **M2 `flange_unit_norm`**：基于 `Decimal` 定点算术执行卡口俗名归一（PL / LPL / EF / RF / E / Z / M / M43 / XPL）、焦距换算（cm→mm / 定焦）、T 光圈、变形宽银幕倍率及画幅对角线覆盖率计算。
- **M3 `mount_graph_catalog`**：编译卡口物理适配图并执行受控束搜索（Beam Search），按 `beam_width`、`max_expansions`、环路访问集合与法兰距余量进行剪枝，绑定 WAL 词典 `(edition_id, config_hash)` 自动失效旧缓存。
- **M4 `vignette_ban_fence`**：校验机械法兰距干涉（短法兰镜头挂深法兰机身）、像场覆盖暗角比（`image_circle_mm / sensor_diagonal_mm`）与后组探入碰撞规则，支持显式优先级裁决及 UTC 半开生效窗 `[effective_from, effective_until)`。
- **M5 `cine_rewrite_scorer`**：结合最大偏移稳定 `logsumexp/softmax`、验证集 NLL 温度缩放校准（ECE 评估）与基于自由能/词元覆盖率的 OOD 拒识门（`REJECT_OOD`）。
- **M6 `mount_release_switch`**：基于 SQLite WAL `BEGIN IMMEDIATE` 实现法兰距词典世代发布、乐观锁防陈旧覆盖（HTTP 409）、UTC 半开生效窗重叠检测、按 `source_id` 同源裁定的平滑收口衔接（`BRIDGED`）/异源拒发（`WindowConflictError`，HTTP 409）、同版本重试幂等（`IDEMPOTENT_REPLAY`）、回滚并发校验与一键回滚；并提供 `query_time` 时刻有效窗解析，供在线召回与候选排序核验，窗外词典不响应。
- **M7 `optic_trace_ledger`**：计算规范化改写摘要哈希 `trace_hash` 并落盘 SQLite WAL 台账，支持同目录原子 JSON 导出（`fsync + os.replace`）与跨世代重放一致性核验。

## 快速运行

```bash
# 运行完整单元测试（纯 Python 3.11 标准库，无需安装第三方包）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行正常示例批 / 退化脏数据演示
PYTHONPATH=src python3 -m lens_mount_query.cli demo
PYTHONPATH=src python3 -m lens_mount_query.cli degraded

# 单条查询改写与词典版本发布
PYTHONPATH=src python3 -m lens_mount_query.cli rewrite --query "PL头 35mm T1.4 S35 转 E卡口"
PYTHONPATH=src python3 -m lens_mount_query.cli release --edition-id ed-2026.12.02 --temperature 1.5

# 启动标准库 HTTP API（默认监听 127.0.0.1:18403）
PYTHONPATH=src python3 -m lens_mount_query.server --host 127.0.0.1 --port 18403
```

## HTTP 接口清单

- `GET /healthz`：健康检查与当前 WAL 词典世代摘要
- `GET /routes`：路由元数据清单
- `POST /api/scan`：原词扫描与字符/字节偏移映射
- `POST /api/normalize`：卡口别名与 `Decimal` 法兰距规格归一
- `POST /api/rewrite`：完整改写、暗角干涉拦截、校准评分与台账落盘
- `POST /api/release/publish`：乐观锁发布新法兰距词典世代（支持 `source_id`/`same_source`/`conflict_policy` 窗口裁定与同版本幂等重试）
- `POST /api/release/rollback`：回滚至历史词典世代（校验 `expected_edition`）
- `GET /api/release/resolve?at=<ISO-8601>`：解析查询时刻所处有效窗的服务世代
- `GET /api/ledger/traces`：查询最近改写哈希台账与统计汇总

`POST /api/rewrite` 与 `POST /api/normalize` 支持 `query_time`（别名 `at`/`as_of`/`effective_at`）：传入后召回与候选排序严格绑定该时刻半开有效窗内的词典世代；缺省仍以 WAL 头世代服务（未来生效版发布后立即接管）。
