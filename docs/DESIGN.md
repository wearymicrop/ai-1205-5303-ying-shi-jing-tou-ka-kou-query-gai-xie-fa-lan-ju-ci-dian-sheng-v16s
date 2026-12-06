# 系统设计文档 · 影视镜头卡口查询改写与法兰距词典生效（`lens_mount_query`）

## 1. 系统定位与架构概览

- 领域方向：`AI/ML - 搜索与推荐`
- 项目主题：影视镜头卡口简称查询改写与法兰距词典生效（`lens_mount_query`）
- 工程形态：纯 Python 3.11 标准库后端（Dataclass 注册式 CLI + `ThreadingHTTPServer` JSON API + SQLite WAL 持久化）
- 主业务对象与交付产物：摄影指导镜头卡口俗名搜索词与画幅法兰距兼容词典 → 跨卡口物理适配改写表达式与暗角干涉禁转拦截单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 卡口光学词元扫描 | 多字节 CJK、全角字符、Emoji 与零宽字符切分，保留原文字符及 UTF-8 字节偏移映射 | 模块门面 `service.py` | `src/lens_mount_query/optic_token_scanner/contracts.py`, `src/lens_mount_query/optic_token_scanner/scanner.py`, `src/lens_mount_query/optic_token_scanner/service.py` | `tests/test_optic_token_scanner.py` |
| 法兰距与单位归一 | 卡口俗名解析、`Decimal` 法兰距差值计算、焦距 cm/mm/定焦换算及像场覆盖率计算 | 模块门面 `service.py` | `src/lens_mount_query/flange_unit_norm/contracts.py`, `src/lens_mount_query/flange_unit_norm/normalizer.py`, `src/lens_mount_query/flange_unit_norm/service.py` | `tests/test_flange_unit_norm.py` |
| 卡口适配图与束搜索 | 物理适配边表编译、环路访问抑制、束宽与最大扩展上限剪枝及世代缓存同步 | 模块门面 `service.py` | `src/lens_mount_query/mount_graph_catalog/contracts.py`, `src/lens_mount_query/mount_graph_catalog/graph_beam.py`, `src/lens_mount_query/mount_graph_catalog/service.py` | `tests/test_mount_graph_catalog.py` |
| 暗角干涉禁转围栏 | 法兰物理干涉、像场暗角比、后组探入碰撞裁决、规则优先级排序与 UTC 半开窗生效 | 模块门面 `service.py` | `src/lens_mount_query/vignette_ban_fence/contracts.py`, `src/lens_mount_query/vignette_ban_fence/fence_rules.py`, `src/lens_mount_query/vignette_ban_fence/service.py` | `tests/test_vignette_ban_fence.py` |
| 改写温度校准评分 | 最大偏移稳定 Softmax/LogSumExp、NLL 温度校准（ECE）与自由能/覆盖率 OOD 拒识 | 模块门面 `service.py` | `src/lens_mount_query/cine_rewrite_scorer/contracts.py`, `src/lens_mount_query/cine_rewrite_scorer/calibration.py`, `src/lens_mount_query/cine_rewrite_scorer/service.py` | `tests/test_cine_rewrite_scorer.py` |
| 词典世代发布开关 | SQLite WAL `BEGIN IMMEDIATE` 乐观锁换版、半开窗重叠检测、SHA-256 `config_hash` 与回滚 | 模块门面 `service.py` | `src/lens_mount_query/mount_release_switch/contracts.py`, `src/lens_mount_query/mount_release_switch/release_ctrl.py`, `src/lens_mount_query/mount_release_switch/service.py` | `tests/test_mount_release_switch.py` |
| 改写哈希审计台账 | 改写规范化摘要哈希落盘、同目录原子 JSON 导出及跨世代重放一致性校验 | 模块门面 `service.py` | `src/lens_mount_query/optic_trace_ledger/contracts.py`, `src/lens_mount_query/optic_trace_ledger/ledger_store.py`, `src/lens_mount_query/optic_trace_ledger/service.py` | `tests/test_optic_trace_ledger.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 (M4) | 多条禁转/暗角规则同时命中同一转接组合时，按 JSON 数组顺序覆盖导致裁决受输入顺序影响 | 编译与裁决阶段按 `(-priority, -severity, rule_id)` 确定性排序并输出同优先级冲突标识 | `src/lens_mount_query/vignette_ban_fence/fence_rules.py:32` | `tests/test_vignette_ban_fence.py::TestVignetteBanFence::test_rule_priority_order_invariant_to_input_shuffle` |
| 版本生效时间窗重叠控制 (M6 / M4) | 词典或禁转规则生效窗使用本地时间或闭区间，导致相邻边界重复生效及重叠窗口未检出 | 统一转为 UTC aware 并以 `[effective_from, effective_until)` 半开判定，同时登记重叠冲突 | `src/lens_mount_query/mount_release_switch/release_ctrl.py:52`, `src/lens_mount_query/vignette_ban_fence/fence_rules.py:83` | `tests/test_mount_release_switch.py::TestMountReleaseSwitch::test_adjacent_half_open_windows_do_not_overlap`, `tests/test_mount_release_switch.py::TestMountReleaseSwitch::test_overlapping_window_is_detected_and_flagged`, `tests/test_vignette_ban_fence.py::TestVignetteBanFence::test_half_open_rule_boundary_utc` |
| 重叠同源裁定与平滑收口 (M6) | 重叠/提前排期下严格排他会防串版但造成空档，无条件并存又可能异源串版 | 发布事务内按 `source_id`/显式 `same_source` 裁定：同源把旧窗 `effective_until` 截断到新 `from`（相邻无空档，`BRIDGED`+`WindowSmoothClose`）；异源或 `reject` 策略抛 `WindowConflictError` 回滚拒发（HTTP 409），血缘未知保留激活+标记 | `src/lens_mount_query/mount_release_switch/windowing.py:150`, `src/lens_mount_query/mount_release_switch/release_ctrl.py:150` | `tests/test_window_governance.py::TestWindowAdjudicationAndIdempotency` |
| 同版本重试幂等与回滚并发校验 (M6) | 网络重试导致同一版本重复插入/重复切换；回滚缺少并发版本校验会覆盖新发布 | 同 `edition_id` 且 `(config_hash, 窗口)` 指纹一致时返回 `IDEMPOTENT_REPLAY` 不写库；同 id 异内容抛 `DuplicateEditionError`；回滚移动头前校验 `expected_edition`，目标已是当前头时重试为只读 no-op | `src/lens_mount_query/mount_release_switch/release_ctrl.py:228` | `tests/test_window_governance.py::TestWindowAdjudicationAndIdempotency::test_retry_same_version_takes_effect_once`, `...::test_rollback_retry_is_idempotent` |
| 查询时刻有效窗核验 (M6/M2/M3) | 在线召回与候选排序始终使用 WAL 头词典，未来版/过期版在错误时刻响应或跨窗别名泄漏 | `resolve_edition_at` 选取半开窗覆盖查询时刻的最新非回滚世代；窗口化管线用该世代 payload 构建隔离别名映射与图/规则/评分缓存，`graph.expand(query, query_time=...)` 绑定窗口边表；无世代覆盖时以空词典输出 `NO_ACTIVE_WINDOW`/`REJECT_OOD` | `src/lens_mount_query/mount_release_switch/service.py:60`, `src/lens_mount_query/cli.py:85`, `src/lens_mount_query/mount_graph_catalog/service.py:52` | `tests/test_window_governance.py::TestWindowedOnlineRecallAndRanking` |
| 并发更新乐观锁冲突拦截 (M6) | 并发词典发布缺少版本比较与事务排他锁，导致陈旧提交静默覆盖最新法兰距规则 | 在 SQLite WAL `BEGIN IMMEDIATE` 事务中校验 `expected_edition` 与头指针一致，失配抛出 `VersionConflictError` | `src/lens_mount_query/mount_release_switch/release_ctrl.py:110` | `tests/test_mount_release_switch.py::TestMountReleaseSwitch::test_optimistic_lock_rejects_stale_expected_edition` |
| 极端得分数值溢出稳定性 (M5) | 极端 Logit（如 `±500`）直接计算指数引发溢出或 NaN，且未校准温度导致置信度虚高 | 采用最大值平移 `stable_logsumexp` 与 `stable_softmax`，并支持黄金分割 NLL 温度校准与 ECE 度量 | `src/lens_mount_query/cine_rewrite_scorer/calibration.py:26` | `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_extreme_logits_softmax_and_logsumexp_stability`, `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_temperature_calibration_reduces_nll_and_ece` |
| 置信度校准与分布外拒识 (M5) | 单个弱匹配候选经 Softmax 归一化后概率恒为 `1.0`，导致非镜头 OOD 检索词被高置信误放行 | 将 OOD 拒识与 Softmax 解耦，联合 `optic_token_coverage`、`max_raw_logit` 与自由能执行 `REJECT_OOD` | `src/lens_mount_query/cine_rewrite_scorer/calibration.py:129` | `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_non_optic_ood_query_rejected_despite_single_path`, `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_weak_single_candidate_with_noise_rejected_as_ood` |
| 多字节混排与偏移映射保真 (M1) | 直接 NFKC 替换或按字节切片导致全角字符、Emoji 与零宽字符混排时原文索引错位 | 保留每个折叠字符到原始码点下标与 UTF-8 字节边界映射，并校验 `raw_query[start:end] == raw_surface` | `src/lens_mount_query/optic_token_scanner/scanner.py:98` | `tests/test_optic_token_scanner.py::TestOpticTokenScanner::test_cjk_emoji_and_zwsp_offset_preservation`, `tests/test_optic_token_scanner.py::TestOpticTokenScanner::test_fullwidth_nfkc_keeps_raw_surface` |
| 束搜索预算与合法序列约束 (M3) | 多跳卡口适配图缺少束宽截断与已访问环路阻断，导致扇出爆炸及 `PL->LPL->PL` 循环扩展 | 在 `expand_beam` 中施加每层 `beam_width`、`max_expansions`、`visited` 集合与长度归一化惩罚 | `src/lens_mount_query/mount_graph_catalog/graph_beam.py:72` | `tests/test_mount_graph_catalog.py::TestMountGraphCatalog::test_beam_width_and_max_expansions_cap_fanout`, `tests/test_mount_graph_catalog.py::TestMountGraphCatalog::test_cycle_avoidance_blocks_repeat_mounts` |
| 版本与参数变更缓存自动失效 (M6 / M3 / M4 / M5) | 法兰距词典权重、禁转规则或温度参数变更后，下游缓存仍返回陈旧改写或评分 | M6 对规范化配置生成 SHA-256 `config_hash`；M3/M4/M5 以 `(edition_id, config_hash)` 绑定缓存并自动失效重建 | `src/lens_mount_query/mount_release_switch/release_ctrl.py:30` | `tests/test_mount_release_switch.py::TestMountReleaseSwitch::test_config_hash_deterministic_and_sensitive_to_edge_order_invariance`, `tests/test_mount_graph_catalog.py::TestMountGraphCatalog::test_cache_invalidates_on_edition_advance`, `tests/test_vignette_ban_fence.py::TestVignetteBanFence::test_fence_cache_flushed_on_rule_change`, `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_scorer_cache_invalidates_on_temperature_policy_update` |

## 4. 核心不变式与一致性约束

- 机械余量精度不变量：全部法兰距差值与转接环厚度均采用两位 `Decimal` 运算，杜绝浮点累积偏差。
- 状态传播一致性：一旦 `mount_release_switch` 推进或回滚词典世代，`mount_graph_catalog`、`vignette_ban_fence` 与 `cine_rewrite_scorer` 在下次请求即刷新并失效旧缓存，并在 `optic_trace_ledger` 写入新 `edition_id` 与 `config_hash`。

## 5. 运行边界与非目标范围

- 当前光学干涉模型面向静态镜头像场与无限远法兰距校验，不模拟浮动镜组近摄对焦呼吸效应与电子触点通讯协议。
