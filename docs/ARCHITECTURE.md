# 架构与核心设计 · ceramic_tile_query — 建陶釉面俗称查询纠错与防滑系数词典灰度服务

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：实现保持原始字符区间映射的 NFKC 釉面俗称扫描、DIN 51130/BS 7976/ISO 10545-3 防滑与吸水率映射、Tarjan SCC 消环与长度归一化约束束搜索改写、湿区半开生效窗低防滑禁代单裁决、温度缩放校准 Softmax 与自由能 OOD 拒识、基于乐观锁与配置哈希失效广播的词典灰度发布，以及 SHA-256 哈希链审计台账。
- **业务场景**：建材搜索工程与质量合规团队校准家装工长瓷砖纹路与吸水率方言查询，拦截湿区低防滑/高吸水率错误代用并控制词典灰度发布风险。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `釉面俗称与物理参数扫描` | 解析工长方言、全半角/Emoji 混排查询并保留原文精确字符区间 | `src/ceramic_tile_query/glaze_dialect_parser/dialect_scanner.py` `src/ceramic_tile_query/glaze_dialect_parser/contracts.py` `src/ceramic_tile_query/glaze_dialect_parser/service.py` | `tests/test_glaze_dialect_parser.py` |
| `防滑与吸水率标准映射` | 将摆锤 PTV、斜坡角与百分比吸水率归一为 DIN 51130 与 ISO 10545-3 等价式 | `src/ceramic_tile_query/slip_rating_norm/pendulum_mapper.py` `src/ceramic_tile_query/slip_rating_norm/contracts.py` `src/ceramic_tile_query/slip_rating_norm/service.py` | `tests/test_slip_rating_norm.py` |
| `瓷砖别名改写格网与束搜索` | 执行 Tarjan SCC 环检测与长度归一化、BIO 转移约束的有限束搜索改写 | `src/ceramic_tile_query/tile_alias_lattice/rewrite_lattice.py` `src/ceramic_tile_query/tile_alias_lattice/contracts.py` `src/ceramic_tile_query/tile_alias_lattice/service.py` | `tests/test_tile_alias_lattice.py` |
| `湿区低防滑禁代守卫` | 校验湿区半开生效时间窗重叠并签发湿区低防滑/高吸水率禁代单 | `src/ceramic_tile_query/wetzone_ban_guard/wet_compliance.py` `src/ceramic_tile_query/wetzone_ban_guard/contracts.py` `src/ceramic_tile_query/wetzone_ban_guard/service.py` | `tests/test_wetzone_ban_guard.py` |
| `吸水率适配与 OOD 排序` | 运行防溢出温度缩放 Softmax、ECE 温度拟合与 Helmholtz 自由能 OOD 拒识 | `src/ceramic_tile_query/porosity_fit_ranker/absorption_scorer.py` `src/ceramic_tile_query/porosity_fit_ranker/contracts.py` `src/ceramic_tile_query/porosity_fit_ranker/service.py` | `tests/test_porosity_fit_ranker.py` |
| `词典灰度分流与跨模块失效` | 执行确定性桶分流、乐观锁版本变更、跨模块缓存失效传播与一键回滚 | `src/ceramic_tile_query/tile_lexicon_rollout/canary_store.py` `src/ceramic_tile_query/tile_lexicon_rollout/contracts.py` `src/ceramic_tile_query/tile_lexicon_rollout/service.py` | `tests/test_tile_lexicon_rollout.py` |
| `建陶审计与哈希链账本` | 记录查询裁决、禁代单与灰度事件，校验 SHA-256 哈希链与裁决数量守恒 | `src/ceramic_tile_query/ceramic_audit_vault/vault_journal.py` `src/ceramic_tile_query/ceramic_audit_vault/contracts.py` `src/ceramic_tile_query/ceramic_audit_vault/service.py` | `tests/test_ceramic_audit_vault.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 别名词典存在循环改写或自引用：迭代 Tarjan SCC 检测多节点环与自环并输出完整环路径 | `src/ceramic_tile_query/tile_alias_lattice/rewrite_lattice.py:19` | `tests/test_tile_alias_lattice.py::TestTileAliasLattice::test_tarjan_scc_detects_multinode_cycle` |
| INV-02 | 同湿区多版防滑规则生效窗重叠：基于半开区间 `[start, end)` 检测区间重叠并按优先级确定性裁决 | `src/ceramic_tile_query/wetzone_ban_guard/wet_compliance.py:39` | `tests/test_wetzone_ban_guard.py::TestWetZoneBanGuard::test_overlapping_half_open_windows_detected` |
| INV-03 | 灰度并发调整时旧版本覆盖新状态：SQLite WAL 事务内基于 `expected_version` 乐观锁拒写并抛出冲突 | `src/ceramic_tile_query/tile_lexicon_rollout/canary_store.py:136` | `tests/test_tile_lexicon_rollout.py::TestTileLexiconRollout::test_optimistic_lock_rejects_stale_version` |
| INV-04 | 候选砖 Logits 达 `±500` 时计算概率：减去局部最大值 `max(logits)` 计算 `stable_logsumexp` 与缩放 Softmax | `src/ceramic_tile_query/porosity_fit_ranker/absorption_scorer.py:37` | `tests/test_porosity_fit_ranker.py::TestPorosityFitRanker::test_extreme_logits_vs_decimal_oracle` |
| INV-05 | 域外非瓷砖噪声查询给出高置信推荐：温度缩放降低 ECE 并用 Helmholtz 自由能阈值触发显式 OOD 拒识 | `src/ceramic_tile_query/porosity_fit_ranker/absorption_scorer.py:53` | `tests/test_porosity_fit_ranker.py::TestPorosityFitRanker::test_ood_free_energy_rejects_out_of_distribution_query` |
| INV-06 | 全半角/Emoji/组合字符混排导致 Span 错位：构建逐字符 NFKC-to-Raw 区间对齐表，确保 `raw[s:e] == slice` | `src/ceramic_tile_query/glaze_dialect_parser/dialect_scanner.py:80` | `tests/test_glaze_dialect_parser.py::TestGlazeDialectParser::test_nfkc_fullwidth_emoji_raw_offsets` |
| INV-07 | 改写束搜索偏短、复读或产出非法 BIO 序列：Wu 长度惩罚 + n-gram 复读阻断 + 严格 BIO/槽位转移掩码 | `src/ceramic_tile_query/tile_alias_lattice/rewrite_lattice.py:171` | `tests/test_tile_alias_lattice.py::TestTileAliasLattice::test_length_normalized_beam_retains_multi_slot_constraints` |
| INV-08 | 灰度升级或参数微调后下游仍复用旧缓存：变更 `(edition_id, config_hash)` 时向三个下游服务广播缓存驱逐并审计 | `src/ceramic_tile_query/tile_lexicon_rollout/service.py:56` | `tests/test_tile_lexicon_rollout.py::TestTileLexiconRollout::test_cross_module_cache_invalidation_on_canary_update` |
