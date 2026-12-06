# 架构与核心设计 · `lens_mount_query` — 影视镜头卡口简称查询改写与法兰距词典引擎

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| 卡口光学词元扫描 | 卡口光学词元扫描；多字节 CJK、全角字符、Emoji 与零宽字符切分，保留原文字符及 UTF-8 字节偏移映射 | `src/lens_mount_query/optic_token_scanner/contracts.py` `src/lens_mount_query/optic_token_scanner/scanner.py` `src/lens_mount_query/optic_token_scanner/service.py` | `tests/test_optic_token_scanner.py` |
| 法兰距与单位归一 | 法兰距与单位归一；卡口俗名解析、`Decimal` 法兰距差值计算、焦距 cm/mm/定焦换算及像场覆盖率计算 | `src/lens_mount_query/flange_unit_norm/contracts.py` `src/lens_mount_query/flange_unit_norm/normalizer.py` `src/lens_mount_query/flange_unit_norm/service.py` | `tests/test_flange_unit_norm.py` |
| 卡口适配图与束搜索 | 卡口适配图与束搜索；物理适配边表编译、环路访问抑制、束宽与最大扩展上限剪枝及世代缓存同步 | `src/lens_mount_query/mount_graph_catalog/contracts.py` `src/lens_mount_query/mount_graph_catalog/graph_beam.py` `src/lens_mount_query/mount_graph_catalog/service.py` | `tests/test_mount_graph_catalog.py` |
| 暗角干涉禁转围栏 | 暗角干涉禁转围栏；法兰物理干涉、像场暗角比、后组探入碰撞裁决、规则优先级排序与 UTC 半开窗生效 | `src/lens_mount_query/vignette_ban_fence/contracts.py` `src/lens_mount_query/vignette_ban_fence/fence_rules.py` `src/lens_mount_query/vignette_ban_fence/service.py` | `tests/test_vignette_ban_fence.py` |
| 改写温度校准评分 | 改写温度校准评分；最大偏移稳定 Softmax/LogSumExp、NLL 温度校准（ECE）与自由能/覆盖率 OOD 拒识 | `src/lens_mount_query/cine_rewrite_scorer/contracts.py` `src/lens_mount_query/cine_rewrite_scorer/calibration.py` `src/lens_mount_query/cine_rewrite_scorer/service.py` | `tests/test_cine_rewrite_scorer.py` |
| 词典世代发布开关 | 词典世代发布开关；SQLite WAL `BEGIN IMMEDIATE` 乐观锁换版、半开窗重叠检测、SHA-256 `config_hash` 与回滚 | `src/lens_mount_query/mount_release_switch/contracts.py` `src/lens_mount_query/mount_release_switch/release_ctrl.py` `src/lens_mount_query/mount_release_switch/service.py` | `tests/test_mount_release_switch.py` |
| 改写哈希审计台账 | 改写哈希审计台账；改写规范化摘要哈希落盘、同目录原子 JSON 导出及跨世代重放一致性校验 | `src/lens_mount_query/optic_trace_ledger/contracts.py` `src/lens_mount_query/optic_trace_ledger/ledger_store.py` `src/lens_mount_query/optic_trace_ledger/service.py` | `tests/test_optic_trace_ledger.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | M4：编译与裁决阶段按 `(-priority, -severity, rule_id)` 确定性排序并输出同优先级冲突标识 | `src/lens_mount_query/vignette_ban_fence/fence_rules.py:32` | `tests/test_vignette_ban_fence.py::TestVignetteBanFence::test_rule_priority_order_invariant_to_input_shuffle` |
| INV-02 | M6 / M4：统一转为 UTC aware 并以 `[effective_from, effective_until)` 半开判定，同时登记重叠冲突 | `src/lens_mount_query/mount_release_switch/release_ctrl.py:52`, `src/lens_mount_query/vignette_ban_fence/fence_rules.py:83` | `tests/test_mount_release_switch.py::TestMountReleaseSwitch::test_adjacent_half_open_windows_do_not_overlap`, `tests/test_mount_release_switch.py::TestMountReleaseSwitch::test_overlapping_window_is_detected_and_flagged`, `tests/test_vignette_ban_fence.py::TestVignetteBanFence::test_half_open_rule_boundary_utc` |
| INV-03 | M6：在 SQLite WAL `BEGIN IMMEDIATE` 事务中校验 `expected_edition` 与头指针一致，失配抛出 `VersionConflictError` | `src/lens_mount_query/mount_release_switch/release_ctrl.py:110` | `tests/test_mount_release_switch.py::TestMountReleaseSwitch::test_optimistic_lock_rejects_stale_expected_edition` |
| INV-04 | M5：采用最大值平移 `stable_logsumexp` 与 `stable_softmax`，并支持黄金分割 NLL 温度校准与 ECE 度量 | `src/lens_mount_query/cine_rewrite_scorer/calibration.py:26` | `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_extreme_logits_softmax_and_logsumexp_stability`, `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_temperature_calibration_reduces_nll_and_ece` |
| INV-05 | M5：将 OOD 拒识与 Softmax 解耦，联合 `optic_token_coverage`、`max_raw_logit` 与自由能执行 `REJECT_OOD` | `src/lens_mount_query/cine_rewrite_scorer/calibration.py:129` | `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_non_optic_ood_query_rejected_despite_single_path`, `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_weak_single_candidate_with_noise_rejected_as_ood` |
| INV-06 | M1：保留每个折叠字符到原始码点下标与 UTF-8 字节边界映射，并校验 `raw_query[start:end] == raw_surface` | `src/lens_mount_query/optic_token_scanner/scanner.py:98` | `tests/test_optic_token_scanner.py::TestOpticTokenScanner::test_cjk_emoji_and_zwsp_offset_preservation`, `tests/test_optic_token_scanner.py::TestOpticTokenScanner::test_fullwidth_nfkc_keeps_raw_surface` |
| INV-07 | M3：在 `expand_beam` 中施加每层 `beam_width`、`max_expansions`、`visited` 集合与长度归一化惩罚 | `src/lens_mount_query/mount_graph_catalog/graph_beam.py:72` | `tests/test_mount_graph_catalog.py::TestMountGraphCatalog::test_beam_width_and_max_expansions_cap_fanout`, `tests/test_mount_graph_catalog.py::TestMountGraphCatalog::test_cycle_avoidance_blocks_repeat_mounts` |
| INV-08 | M6 / M3 / M4 / M5：M6 对规范化配置生成 SHA-256 `config_hash`；M3/M4/M5 以 `(edition_id, config_hash)` 绑定缓存并自动失效重建 | `src/lens_mount_query/mount_release_switch/release_ctrl.py:30` | `tests/test_mount_release_switch.py::TestMountReleaseSwitch::test_config_hash_deterministic_and_sensitive_to_edge_order_invariance`, `tests/test_mount_graph_catalog.py::TestMountGraphCatalog::test_cache_invalidates_on_edition_advance`, `tests/test_vignette_ban_fence.py::TestVignetteBanFence::test_fence_cache_flushed_on_rule_change`, `tests/test_cine_rewrite_scorer.py::TestCineRewriteScorer::test_scorer_cache_invalidates_on_temperature_policy_update` |
