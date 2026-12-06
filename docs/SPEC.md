# 接口与数值契约规范 (`SPEC.md`)

## 1. 核心数据契约

- **定点光学算术**：所有焦距（`focal_mm`）、法兰距（`ffd_mm`）、卡口内径（`throat_mm`）、像场直径（`lens_image_circle_mm`）、传感器对角线（`diagonal_mm`）、转接环最小厚度（`min_thickness_mm`）与后组探入深度（`rear_protrusion_mm`）一律使用 `decimal.Decimal`（两位小数 `0.01`，`ROUND_HALF_UP`）计算；覆盖率 `coverage_ratio` 保留四位小数 `0.0001`。
- **物理法兰余量公式**：
  $$\Delta_{\text{clearance}} = \text{FFD}_{\text{lens}} - \text{FFD}_{\text{body}} - \sum_{e \in \text{path}} t_e$$
  在无光学中继镜组（`optical_relay == false`）时，若 $\Delta_{\text{clearance}} < -0.05\text{ mm}$ 则判定机械不可合焦并剪枝/拦截。
- **像场暗角判定公式**：
  $$\text{ratio} = \frac{D_{\text{image\_circle}}}{D_{\text{sensor\_diagonal}}}$$
  默认阻断阈值 `vignette_block_ratio = 0.88`，警告阈值 `vignette_warn_ratio = 0.95`；若用户显式要求 `无暗角`，阻断阈值收紧为 `1.00`。
- **字符与字节偏移不变量**：任意扫描出的 `MountToken` 必须满足 `raw_query[span.char_start:span.char_end] == span.raw_surface`，且 `raw_query.encode("utf-8")[span.byte_start:span.byte_end].decode("utf-8") == span.raw_surface`。

## 2. 数值稳定性与校准门限

- **Stable LogSumExp / Softmax**：对任意幅值 Logit 向量 $z \in [-500, +500]^K$，先平移最大值 $m = \max_i (z_i / T)$ 后计算 $\exp(z_i / T - m)$，防止浮点溢出与 `0/0` NaN。
- **OOD 拒识机制**：即使仅剩 1 条弱候选使 Softmax 归一化概率为 `1.0`，系统仍独立校验自由能 `free_energy`、最高原始 Logit `max_raw_logit >= ood_min_raw_logit` 与光学词元覆盖率 `optic_token_coverage >= ood_min_token_coverage`，不满足时一律输出 `REJECT_OOD`。

## 3. SQLite WAL 世代与缓存失效契约

- **乐观锁防覆盖**：`publish_edition` 在 `BEGIN IMMEDIATE` 事务内校验 `expected_edition == active_lexicon_head.edition_id`，失配返回 `VersionConflictError`（HTTP 409）；`rollback_edition` 在实际移动头指针时执行同样的并发版本校验。
- **半开生效区间**：词典世代与禁转规则均以 UTC aware `[effective_from, effective_until)` 半开区间表示；同时间窗重叠会在发布结果中记录 `EditionOverlapConflict`。相邻窗口 `[t0,t1)` + `[t1,t2)` 不算重叠，边界时刻 `t1` 归属新版。
- **重叠照样激活与同源裁定**：重叠本身不是硬错误，新版仍落库并接管 WAL 头。发布时按新旧版 `source_id`（或请求显式 `same_source`/`conflict_policy`）裁定：
  - 同源（`auto` 策略下关系为 `same`，或显式 `same_source=true`、`bridge` 策略）：执行**平滑收口**，把重叠旧版的 `effective_until` 截断为新版 `effective_from`，使两窗相邻、无空档，结果 `resolution="BRIDGED"` 并返回 `WindowSmoothClose` 记录；
  - 异源（关系为 `different`，或显式 `same_source=false`、`reject` 严格排他策略）：抛 `WindowConflictError`（HTTP 409，错误码 `WINDOW_CONFLICT_UNRESOLVED`），事务回滚、头指针与历史均不变——生效窗冲突未消解时不得静默上线；
  - 血缘未知（如无 `source_id` 的种子版）或 `allow` 策略：保留旧行为，激活新版并在 `overlap_conflicts`/`adjudication` 中登记，`resolution="OVERLAP_FLAGGED"`。
- **同版本重试幂等**：以 `edition_id` 为版本身份；重复发布同一 `edition_id` 且 `config_hash` 与生效区间完全一致时，直接返回已持久化世代（`resolution="IDEMPOTENT_REPLAY"`、`idempotent=true`），不新增行、不移动头、不重复收口；同一 `edition_id` 携带不同内容/窗口则抛 `DuplicateEditionError`（`VersionConflictError` 子类）。对已位于目标版本的回滚重试同样是只读幂等 no-op。
- **查询时刻有效窗核验**：在线召回（卡口别名/规格归一）与候选排序（适配图束搜索）都接受查询时刻 `query_time`（别名 `at`/`as_of`/`effective_at`，ISO-8601 或 UTC datetime，缺省为当前时刻仅用于规则窗判定）。`MountReleaseSwitchService.resolve_edition_at/resolve_serving_edition` 在所有非 `ROLLED_BACK` 世代中选取半开窗包含该时刻的最新世代（重叠时按 `edition_seq` 确定性取新）；窗口外世代（含已回滚世代）的 mounts/edges/rules 不进入本次召回与排序，窗口内无任何世代时返回 `NO_ACTIVE_WINDOW` 并以空词典执行（召回 `UNKNOWN_MOUNT` → `REJECT_OOD`）。不带 `query_time` 的既有在线路径仍以 WAL 头世代为准，故未来生效版发布后立即接管改写。
- **配置摘要失效键**：`config_hash` 对归一化排序后的 `mounts`、`adapter_edges`、`ban_rules` 与 `policy` 计算 SHA-256；下游 `mount_graph_catalog`、`vignette_ban_fence` 与 `cine_rewrite_scorer` 以 `(edition_id, config_hash)` 作为缓存主键，世代推进或回滚立即触发清空与重算；查询时刻作用域使用按世代隔离的图/规则/策略缓存，不污染头世代缓存。

## 4. 退化原因码表

| 原因码 | 触发条件 | 处理结论 |
|---|---|---|
| `ERR_FLANGE_PHYSICAL_INCOMPATIBLE` | 短法兰镜头转接深法兰机身且无光学中继 | `BLOCKED` 签发禁转单 |
| `ERR_VIGNETTE_CIRCLE_DEFICIT` | 镜头像场覆盖比低于画幅门限 | `BLOCKED` 签发暗角拦截单 |
| `ERR_REAR_PROTRUSION_COLLISION` | 后组探入深度超过机身/转接环安全上限 | `BLOCKED` 签发碰撞拦截单 |
| `LOW_OPTIC_TOKEN_COVERAGE` | 非光学查询词元覆盖率低于 `0.34` | `REJECT_OOD` 拒识 |
| `OOD_ENERGY_AND_LOGIT_ABSTENTION` | 自由能过高或最高原始 Logit 低于门限 | `REJECT_OOD` 拒识 |
