> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# ceramic_tile_query — 建陶釉面俗称查询纠错与防滑系数词典灰度服务

纯 Python 3.11 标准库实现的建陶搜索查询纠错、DIN 51130 / ISO 10545-3 标准化映射、湿区低防滑禁代单裁决、温度校准排序与词典灰度发布后端系统（CLI + `ThreadingHTTPServer` JSON API，无任何第三方依赖）。

## 目录结构

- `src/ceramic_tile_query/glaze_dialect_parser/`：保留原始字符跨度的 NFKC 方言与物理约束扫描器
- `src/ceramic_tile_query/slip_rating_norm/`：DIN 51130 (`R9..R13`)、BS 7976 (`PTV`)、DIN 51097 (`A/B/C`) 与 ISO 10545-3 (`BIa..BIII`) 等价映射
- `src/ceramic_tile_query/tile_alias_lattice/`：Tarjan SCC 环检测与 Wu 长度归一化 + BIO 约束束搜索改写
- `src/ceramic_tile_query/wetzone_ban_guard/`：半开生效窗冲突检测与湿区低防滑禁代单 (`WetZoneBanOrder`) 签发
- `src/ceramic_tile_query/porosity_fit_ranker/`：防溢出温度缩放 Softmax、ECE 校准与 Helmholtz 自由能 OOD 拒识
- `src/ceramic_tile_query/tile_lexicon_rollout/`：确定性桶分流、SQLite WAL 乐观锁灰度变更与跨模块缓存失效传播
- `src/ceramic_tile_query/ceramic_audit_vault/`：SHA-256 哈希链审计台账与原子化 JSON 快照导出
- `src/ceramic_tile_query/core/ceramic_db.py`：SQLite WAL 存储管理、原子 JSON 写入与只读容器可写运行时路径解析
- `src/ceramic_tile_query/pipeline.py`、`cli.py`、`server.py`：全链路编排、命令行工具与 HTTP API

## 快速运行（仅使用 Python 3.11 标准库）

运行全部单元测试（共 8 个测试文件，兼容只读挂卷 `/work:ro`）：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

运行全量样例批次演示与退化边界验证：

```bash
PYTHONPATH=src python3 -m ceramic_tile_query.cli demo
PYTHONPATH=src python3 -m ceramic_tile_query.cli degraded
```

单条工长查询解析：

```bash
PYTHONPATH=src python3 -m ceramic_tile_query.cli query --text "亮面抛釉砖 吸水率3.5% R9 铺淋浴房地面" --zone SHOWER_FLOOR
```

启动标准库 HTTP API 服务（默认端口 `8000`，Compose 映射宿主机 `${PORT:-18602}`）：

```bash
PYTHONPATH=src python3 -m ceramic_tile_query.server --host 0.0.0.0 --port 8000
```

## Docker Compose 部署

```bash
docker compose up --build
curl http://127.0.0.1:18602/healthz
curl http://127.0.0.1:18602/routes
```
