# 技术规格与数据契约 (`SPEC.md`)

## 1. 模块间数据结构契约

1. `glaze_dialect_parser.contracts`
   - `DialectToken(token_id, category, canonical_hint, normalized_text, raw_slice, raw_start, raw_end, confidence, numeric_value, comparator)`
   - 字符对齐不变量：任意词元满足 `raw_query[raw_start:raw_end] == raw_slice`，组合重音符号归并到其基础码位区间，全半角兼容展开（如 `Ｒ１１`、`０．５％`）回指源字符串闭开区间。
2. `slip_rating_norm.contracts`
   - `SlipAbsorptionProfile(din_grade, din_rank, barefoot_grade, barefoot_rank, estimated_ptv, iso_absorption_band, absorption_pct, absorption_bound_expr, equivalence_formula, conflicts)`
   - 保守裁决规则：当文本声称等级（如 `R11`）与实测摆锤 `PTV` 或坡度角折算等级冲突时，取物理下界 `min(ranks)` 并记录 `SLIP_SIGNAL_CONFLICT_CONSERVATIVE_MIN`。
3. `tile_alias_lattice.contracts`
   - `AliasRule(src, dst, weight, slot)`，其中 `slot ∈ {BODY, FINISH, ABSORPTION, SLIP, ZONE}`。
   - `RewriteHypothesis(canonical_tokens, bio_tags, slot_assignments, raw_log_score, length_normalized_score, equivalence_expression, valid_transitions)`。
4. `wetzone_ban_guard.contracts`
   - `WetZonePolicy(policy_id, zone, min_din_grade, min_barefoot, max_absorption_pct, effective_from, effective_to, priority)`，生效时间窗定义为半开区间 `[effective_from, effective_to)`。
   - `WetZoneBanOrder(allowed, ban_order_id, ban_title, zone, applied_policy_id, violated_clauses, ...)`，违规时 `ban_title = "湿区低防滑禁代单"`。
5. `porosity_fit_ranker.contracts`
   - `PorosityRankResult(query_id, edition_id, config_hash, temperature, free_energy, ood_energy_threshold, ood_rejected, abstained, rejection_reason, top_confidence, candidates)`。
6. `tile_lexicon_rollout.contracts`
   - `CanaryRouteDecision(routing_key, bucket, canary_pct, selected_edition_id, selected_version, config_hash, is_canary)`。
   - `RolloutPropagationReceipt(action, edition_id, version, config_hash, canary_pct, evicted_caches, audit_entry_id)`。
7. `ceramic_audit_vault.contracts`
   - `VaultAuditEntry(seq_id, entry_id, event_type, edition_id, config_hash, query_id, verdict, payload, prev_hash, entry_hash, created_at)`。

## 2. 核心数学公式与数值容限

1. **Wu 长度归一化束搜索得分**：
   $$\text{score}_{\text{norm}}(h) = \frac{\sum_{t=1}^{L} (\log w_t + \text{bonus}_t)}{\left(\frac{5 + L}{6}\right)^{\alpha}}, \quad \alpha = 0.65$$
2. **数值稳定温度缩放 Softmax（相对 80 位 Decimal Oracle 最大误差 `< 1e-6`）**：
   $$m = \max_i \frac{z_i}{T}, \quad P(y=i \mid x) = \frac{\exp(z_i/T - m)}{\sum_j \exp(z_j/T - m)}, \quad T > 0$$
3. **Helmholtz 自由能 OOD 判别**：
   $$E(x; T) = -T \left(m + \log \sum_j \exp\left(\frac{z_j}{T} - m\right)\right)$$
   当 `has_ceramic_signal == False` 或 `E(x; T) > ood_energy_threshold`（默认 `-1.35`）时，置 `ood_rejected = True` 与 `abstained = True`。
4. **期待校准误差 (ECE)**：
   $$\text{ECE} = \sum_{b=1}^{B} \frac{|B_b|}{N} \left|\text{acc}(B_b) - \text{conf}(B_b)\right|$$
5. **ISO 10545-3 吸水率精确分区（基于 `Decimal` 边界判定）**：
   - `BIa`: $0 \le E \le 0.5\%$
   - `BIb`: $0.5\% < E \le 3.0\%$
   - `BIIa`: $3.0\% < E \le 6.0\%$
   - `BIIb`: $6.0\% < E \le 10.0\%$
   - `BIII`: $E > 10.0\%$
6. **DIN 51130 半开斜坡角区间**：
   - `R9`: $[6^\circ, 10^\circ)$，`R10`: $[10^\circ, 19^\circ)$，`R11`: $[19^\circ, 27^\circ)$，`R12`: $[27^\circ, 35^\circ)$，`R13`: $[35^\circ, +\infty)$。
7. **确定性灰度分流桶**：
   $$\text{bucket} = \text{int}(\text{SHA256}(\text{canary\_edition\_id} + \text{":"} + \text{routing\_key})[:8], 16) \bmod 100$$

## 3. 退化与异常原因码

| 原因码 / 异常 | 触发模块 | HTTP 状态码 | 含义 |
|---|---|---|---|
| `NO_CERAMIC_TOKENS_DETECTED` | `glaze_dialect_parser` | `200` (传递至 OOD 拒识) | 输入不包含有效建陶词元 |
| `SLIP_SIGNAL_CONFLICT_CONSERVATIVE_MIN` | `slip_rating_norm` | `200` | 文本防滑等级高于实测 PTV/坡度角，按最小值兜底 |
| `ALIAS_CYCLE_DETECTED` | `tile_alias_lattice` | `422` | 别名图存在自环或强连通分量环 |
| `STALE_CACHE_REJECTED` | `tile_alias_lattice` | `409` | 调用方传入过期配置哈希 |
| `WETZONE_POLICY_WINDOW_OVERLAP` | `wetzone_ban_guard` | `422` | 同湿区存在重叠半开生效时间窗 |
| `LOW_SLIP_RATING_BANNED` / `HIGH_POROSITY_BANNED` | `wetzone_ban_guard` | `200` (签发禁代单) | 湿区防滑或吸水率不达标 |
| `OOD_HIGH_FREE_ENERGY` | `porosity_fit_ranker` | `200` (`abstained=true`) | 自由能高于门限，拒绝推荐 |
| `STALE_VERSION_CONFLICT` | `tile_lexicon_rollout` | `409` | 乐观锁 `expected_version` 与库内版本不匹配 |
| `HOTFIX_PENDING_VERIFICATION` | `tile_lexicon_rollout` | `200` (`effective=false`) | 热修补丁仍在核验中，定时调流被闸门拦截，线上版本与流量维持原样 |
| `HOTFIX_NOT_VERIFIED` / `HOTFIX_ALREADY_PENDING` / `HOTFIX_ALREADY_PUBLISHED` | `tile_lexicon_rollout` | `409` | 热修生命周期状态不允许当前操作（未核验不可发布、同版只允许一个在途补丁等） |
| `TRAFFIC_WITHDRAWN_BY_ROLLBACK` | `tile_lexicon_rollout` | `409` | 灰度回滚归零后，纯词条热修不得恢复已撤流量 |
| `RULE_VERSION_DRIFT` | `tile_lexicon_rollout` / `pipeline` | `409` | 询单路由、别名改写、湿区判定、落账之间观测到不同规则版本，整单按新版本重路由 |
| `BROKEN_HASH_CHAIN_AT` | `ceramic_audit_vault` | `200` (`chain_valid=false`) | 审计台账记录被修改或断链 |

## 4. 规则热修与调流闸门不变式

1. **补丁与线上版本隔离**：热修补丁独立写入 `hotfix_patches` 表并携带 `base_version`/`base_config_hash`；在 `VERIFIED` 并原子发布前，`lexicon_editions` 与 `rollout_pointer` 不发生任何变更。
2. **核验失败保留原版**：合并后候选载荷存在别名环（含自环，Tarjan SCC）或同湿区半开生效窗 `[from, to)` 重叠时，补丁置 `REJECTED`，线上版本号、配置哈希与流量比例保持不变；严格调用模式抛 `HotfixValidationError`（HTTP 422）。
3. **调流闸门**：存在 `PENDING_VERIFICATION` 在途补丁时，`adjust_traffic_with_gate` 返回 `effective=false` 与原因码，不写线上状态；回执给出继续生效的版本号、配置哈希与精确流量归属（canary/baseline 百分比、流量世代）。
4. **回滚流量守恒**：回滚将 `canary_pct` 置 0 并把所有在途补丁置 `SUPERSEDED`，同时在 `rollout_traffic_epochs` 记录回滚世代；此后纯词条热修（无显式调流）发布保持 0% 流量，任何 `canary_pct > 0` 的热修发布请求被 `TRAFFIC_WITHDRAWN_BY_ROLLBACK` 拒绝。重新放量必须走独立的显式调流动作。
5. **并发热修同版约束**：`route_and_snapshot` 在同一把卷影锁内解析路由与版本快照；别名改写、湿区判定、排序与审计落账前后均经 `assert_snapshot_consistency` 校验同一 `(edition_id, config_hash)`，漂移时整单重试，禁止跨版本拼装。
6. **热修发布回执**：`HotfixPublishReceipt` 必含 `published_version`、新 `config_hash`、`canary_pct` 与 `traffic_assignment`（基线/灰度版本、双方流量百分比、`traffic_generation`、`last_rollback_generation`），并附三模块缓存驱逐计数与审计条目 ID。
