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

- **乐观锁防覆盖**：`publish_edition` 在 `BEGIN IMMEDIATE` 事务内校验 `expected_edition == active_lexicon_head.edition_id`，失配返回 `VersionConflictError`（HTTP 409）。
- **半开生效区间**：词典世代与禁转规则均以 UTC aware `[effective_from, effective_until)` 半开区间表示；同时间窗重叠会在发布结果中记录 `EditionOverlapConflict`。
- **配置摘要失效键**：`config_hash` 对归一化排序后的 `mounts`、`adapter_edges`、`ban_rules` 与 `policy` 计算 SHA-256；下游 `mount_graph_catalog`、`vignette_ban_fence` 与 `cine_rewrite_scorer` 以 `(edition_id, config_hash)` 作为缓存主键，世代推进或回滚立即触发清空与重算。

## 4. 退化原因码表

| 原因码 | 触发条件 | 处理结论 |
|---|---|---|
| `ERR_FLANGE_PHYSICAL_INCOMPATIBLE` | 短法兰镜头转接深法兰机身且无光学中继 | `BLOCKED` 签发禁转单 |
| `ERR_VIGNETTE_CIRCLE_DEFICIT` | 镜头像场覆盖比低于画幅门限 | `BLOCKED` 签发暗角拦截单 |
| `ERR_REAR_PROTRUSION_COLLISION` | 后组探入深度超过机身/转接环安全上限 | `BLOCKED` 签发碰撞拦截单 |
| `LOW_OPTIC_TOKEN_COVERAGE` | 非光学查询词元覆盖率低于 `0.34` | `REJECT_OOD` 拒识 |
| `OOD_ENERGY_AND_LOGIT_ABSTENTION` | 自由能过高或最高原始 Logit 低于门限 | `REJECT_OOD` 拒识 |
