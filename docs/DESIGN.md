# 系统设计文档 · 建陶釉面俗称查询纠错与防滑系数词典灰度（`ceramic_tile_query`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 形态：纯后端 CLI/API
- 核心机制：实现保持原始字符区间映射的 NFKC 釉面俗称扫描、DIN 51130/BS 7976/ISO 10545-3 防滑与吸水率映射、Tarjan SCC 消环与长度归一化约束束搜索改写、湿区半开生效窗低防滑禁代单裁决、温度缩放校准 Softmax 与自由能 OOD 拒识、基于乐观锁与配置哈希失效广播的词典灰度发布，以及 SHA-256 哈希链审计台账。
- 使用者与场景：建材搜索工程与质量合规团队校准家装工长瓷砖纹路与吸水率方言查询，拦截湿区低防滑/高吸水率错误代用并控制词典灰度发布风险。
- **业务对象与输出**：对象：家装工长瓷砖纹路吸水率方言查询与防滑等级灰度词典；结果：标准吸水率防滑等价改写式与湿区低防滑禁代单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 釉面俗称与物理参数扫描 | 解析工长方言、全半角/Emoji 混排查询并保留原文精确字符区间 | `POST /api/v1/ceramic/dialect/parse` | `src/ceramic_tile_query/glaze_dialect_parser/dialect_scanner.py` `src/ceramic_tile_query/glaze_dialect_parser/contracts.py` `src/ceramic_tile_query/glaze_dialect_parser/service.py` | `tests/test_glaze_dialect_parser.py` |
| 防滑与吸水率标准映射 | 将摆锤 PTV、斜坡角与百分比吸水率归一为 DIN 51130 与 ISO 10545-3 等价式 | `POST /api/v1/ceramic/slip/normalize` | `src/ceramic_tile_query/slip_rating_norm/pendulum_mapper.py` `src/ceramic_tile_query/slip_rating_norm/contracts.py` `src/ceramic_tile_query/slip_rating_norm/service.py` | `tests/test_slip_rating_norm.py` |
| 瓷砖别名改写格网与束搜索 | 执行 Tarjan SCC 环检测与长度归一化、BIO 转移约束的有限束搜索改写 | `POST /api/v1/ceramic/lattice/rewrite` | `src/ceramic_tile_query/tile_alias_lattice/rewrite_lattice.py` `src/ceramic_tile_query/tile_alias_lattice/contracts.py` `src/ceramic_tile_query/tile_alias_lattice/service.py` | `tests/test_tile_alias_lattice.py` |
| 湿区低防滑禁代守卫 | 校验湿区半开生效时间窗重叠并签发湿区低防滑/高吸水率禁代单 | `POST /api/v1/ceramic/wetzone/evaluate` | `src/ceramic_tile_query/wetzone_ban_guard/wet_compliance.py` `src/ceramic_tile_query/wetzone_ban_guard/contracts.py` `src/ceramic_tile_query/wetzone_ban_guard/service.py` | `tests/test_wetzone_ban_guard.py` |
| 吸水率适配与 OOD 排序 | 运行防溢出温度缩放 Softmax、ECE 温度拟合与 Helmholtz 自由能 OOD 拒识 | `POST /api/v1/ceramic/ranker/score` | `src/ceramic_tile_query/porosity_fit_ranker/absorption_scorer.py` `src/ceramic_tile_query/porosity_fit_ranker/contracts.py` `src/ceramic_tile_query/porosity_fit_ranker/service.py` | `tests/test_porosity_fit_ranker.py` |
| 词典灰度分流与跨模块失效 | 执行确定性桶分流、乐观锁版本变更、跨模块缓存失效传播与一键回滚 | `POST /api/v1/ceramic/rollout/transition` | `src/ceramic_tile_query/tile_lexicon_rollout/canary_store.py` `src/ceramic_tile_query/tile_lexicon_rollout/contracts.py` `src/ceramic_tile_query/tile_lexicon_rollout/service.py` | `tests/test_tile_lexicon_rollout.py` |
| 建陶审计与哈希链账本 | 记录查询裁决、禁代单与灰度事件，校验 SHA-256 哈希链与裁决数量守恒 | `GET /api/v1/ceramic/audit/verify` | `src/ceramic_tile_query/ceramic_audit_vault/vault_journal.py` `src/ceramic_tile_query/ceramic_audit_vault/contracts.py` `src/ceramic_tile_query/ceramic_audit_vault/service.py` | `tests/test_ceramic_audit_vault.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 同义图与依赖环路检测 | 别名词典存在循环改写或自引用；直觉处理易导致：递归展开引发死循环或栈溢出 | 迭代 Tarjan SCC 检测多节点环与自环并输出完整环路径 | `src/ceramic_tile_query/tile_alias_lattice/rewrite_lattice.py:19` | `tests/test_tile_alias_lattice.py::TestTileAliasLattice::test_tarjan_scc_detects_multinode_cycle` |
| 版本生效时间窗重叠控制 | 同湿区多版防滑规则生效窗重叠；直觉处理易导致：裁决结果随字典遍历顺序漂移 | 基于半开区间 `[start, end)` 检测区间重叠并按优先级确定性裁决 | `src/ceramic_tile_query/wetzone_ban_guard/wet_compliance.py:39` | `tests/test_wetzone_ban_guard.py::TestWetZoneBanGuard::test_overlapping_half_open_windows_detected` |
| 并发更新乐观锁冲突拦截 | 灰度并发调整时旧版本覆盖新状态；直觉处理易导致：后到的陈旧请求静默覆盖高版本分流比 | SQLite WAL 事务内基于 `expected_version` 乐观锁拒写并抛出冲突 | `src/ceramic_tile_query/tile_lexicon_rollout/canary_store.py:136` | `tests/test_tile_lexicon_rollout.py::TestTileLexiconRollout::test_optimistic_lock_rejects_stale_version` |
| 极端得分数值溢出稳定性 | 候选砖 Logits 达 `±500` 时计算概率；直觉处理易导致：直接 `math.exp` 触发上溢异常或 `0/0` NaN | 减去局部最大值 `max(logits)` 计算 `stable_logsumexp` 与缩放 Softmax | `src/ceramic_tile_query/porosity_fit_ranker/absorption_scorer.py:37` | `tests/test_porosity_fit_ranker.py::TestPorosityFitRanker::test_extreme_logits_vs_decimal_oracle` |
| 置信度校准与分布外拒识 | 域外非瓷砖噪声查询给出高置信推荐；直觉处理易导致：未校准 Softmax 对陌生文本输出高概率误放行 | 温度缩放降低 ECE 并用 Helmholtz 自由能阈值触发显式 OOD 拒识 | `src/ceramic_tile_query/porosity_fit_ranker/absorption_scorer.py:53` | `tests/test_porosity_fit_ranker.py::TestPorosityFitRanker::test_ood_free_energy_rejects_out_of_distribution_query` |
| 多字节混排与偏移映射保真 | 全半角/Emoji/组合字符混排导致 Span 错位；直觉处理易导致：先做 NFKC 或按字节切片导致回切原文偏移错误 | 构建逐字符 NFKC-to-Raw 区间对齐表，确保 `raw[s:e] == slice` | `src/ceramic_tile_query/glaze_dialect_parser/dialect_scanner.py:80` | `tests/test_glaze_dialect_parser.py::TestGlazeDialectParser::test_nfkc_fullwidth_emoji_raw_offsets` |
| 束搜索预算与合法序列约束 | 改写束搜索偏短、复读或产出非法 BIO 序列；直觉处理易导致：无长度归一化截断物理约束，或产出 `O -> I-BODY` | Wu 长度惩罚 + n-gram 复读阻断 + 严格 BIO/槽位转移掩码 | `src/ceramic_tile_query/tile_alias_lattice/rewrite_lattice.py:171` | `tests/test_tile_alias_lattice.py::TestTileAliasLattice::test_length_normalized_beam_retains_multi_slot_constraints` |
| 版本与参数变更缓存自动失效 | 灰度升级或参数微调后下游仍复用旧缓存；直觉处理易导致：改写格网、禁代规则或温度参数仍命中陈旧内存缓存 | 变更 `(edition_id, config_hash)` 时向三个下游服务广播缓存驱逐并审计 | `src/ceramic_tile_query/tile_lexicon_rollout/service.py:56` | `tests/test_tile_lexicon_rollout.py::TestTileLexiconRollout::test_cross_module_cache_invalidation_on_canary_update` |
| 热修补丁核验失败保留原版 | 别名环或湿区生效窗重叠的规则若直接发布，会让线上改写死循环或湿区裁决随字典顺序漂移；直觉处理易导致：先写库再校验，失败时线上版本已被污染 | 补丁独立暂存于 `hotfix_patches`（带 base 版本/哈希），先跑 Tarjan SCC 与半开窗重叠核验，失败置 `REJECTED` 且不触碰 `lexicon_editions`/`rollout_pointer`，通过后单事务原子发布并版本号 +1 | `src/ceramic_tile_query/tile_lexicon_rollout/service.py` `submit_hotfix` / `canary_store.py` `publish_hotfix_atomic` | `tests/test_hotfix_rollout.py::TestHotfixVerificationFailure` |
| 调流时间到达但热修未核验完 | 工地按计划调流时补丁仍在核验；直觉处理易导致：把未经核验的规则连同新流量一起放出，或静默丢弃调流请求无回执 | `adjust_traffic_with_gate` 闸门：有 `PENDING_VERIFICATION` 补丁时返回 `effective=false`，明确继续生效的版本/哈希与流量归属且不写状态；核验通过后闸门放行 | `src/ceramic_tile_query/tile_lexicon_rollout/service.py` `adjust_traffic_with_gate` | `tests/test_hotfix_rollout.py::TestTrafficAdjustmentGate` |
| 回滚归零后词条修复误恢复流量 | 回滚已撤回灰度流量，后续纯词条热修若携带旧 `canary_pct` 会悄悄重新放量；直觉处理易导致：已止血事故流量被词表更新重新打开 | 流量世代单例表记录回滚世代；回滚关闭全部在途补丁；纯词条发布走 `preserve_traffic` 保持指针流量不变，带 `canary_pct>0` 的发布被 `TRAFFIC_WITHDRAWN_BY_ROLLBACK` 拒绝，重新放量须显式调流 | `src/ceramic_tile_query/tile_lexicon_rollout/canary_store.py` `rollback_to_baseline` / `publish_hotfix_atomic` | `tests/test_hotfix_rollout.py::TestRollbackWithdrawsTraffic` |
| 并发热修跨版本拼装 | 热修发布与询单并发时，路由选了旧版、改写/湿区/落账读到新版；直觉处理易导致：同一单据各阶段规则版本不一致，裁决无法复盘 | 卷影锁内 `route_and_snapshot` 取一致快照，阶段间 `assert_snapshot_consistency` 校验同一哈希，检测到 `RULE_VERSION_DRIFT` 整单按新版本重试，审计记录流量世代 | `src/ceramic_tile_query/pipeline.py` `resolve_query` / `tile_lexicon_rollout/service.py` | `tests/test_hotfix_rollout.py::TestSameVersionSnapshotAndConcurrency`、`tests/test_hotfix_pipeline_integration.py` |

## 4. 核心不变式与一致性约束

- 数值基线对账：在 `[500.0, 498.5, -500.0]` 极端分布下，`temperature_scaled_softmax` 与 80 位 `Decimal` 高精度参考基线逐元素误差 `< 1e-6`，且满足平移不变性 `softmax(x + c) == softmax(x)`。
- 审计守恒不变量：审计台账内所有 `QUERY_EVALUATED` 记录满足 `query_events_total == allowed_count + banned_count + abstained_count`，且任意行篡改均破坏 SHA-256 链校验。
- 只读容器兼容：所有 SQLite WAL 与 JSON 清单仅写入 `TMPDIR` 或 `CERAMIC_TILE_RUNTIME_DIR`，不修改源码目录或 `sample_data/`。

## 5. 运行边界与非目标范围

- 当前版本基于纯 Python 3.11 标准库与本地 SQLite WAL 运行，不包含外部多机分布式共识或图像纹理特征提取。
