> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 亲子研学营地精排与主题打散截团时效重排（`study_camp_rank`）

基于 **Python 3.11 纯标准库** 实现的亲子研学营地精排重排引擎，围绕家长周末选营场景提供 IPS 位置纠偏与 OOD 拒识估计、半开截团窗口 `[open, cutoff)` 临近成团提权、最大余额法主题配额守恒、滑动窗口学科打散以及 SQLite WAL 乐观锁策略版本广播能力。

## 目录结构

```text
├── configs/                  # 默认重排策略与校验策略配置
├── sample_data/              # 标准研学目录、家长会话与脏数据边界样本
├── src/study_camp_rank/      # M1..M7 独立子包 + core WAL 内核 + CLI/HTTP 服务
│   ├── core/                 # SQLite WAL 与原子 JSON 快照工具
│   ├── camp_profile_encoder/ # M1: 主题/适龄段/余位/时间窗口编码与空列表保护
│   ├── parent_click_estimator/# M2: IPS 纠偏、Max-Shifted Softmax 与 OOD 拒识
│   ├── cutoff_boost_timer/   # M4: 半开截团窗口过滤与临近成团余位提权
│   ├── group_seat_conserver/ # M5: 最大余额法主题配额守恒分配
│   ├── subject_scatter_guard/# M3: 连续不连屏滑动打散窗与哈希缓存失效
│   ├── camp_rank_archive/    # M7: 审计档案落库与原子 JSON 快照导出
│   ├── camp_strategy_store/  # M6: WAL 乐观锁发版/回滚与 config_hash 广播
│   ├── cli.py                # CLI 入口 (demo / degraded / rerank-camps / update-strategy)
│   └── server.py             # ThreadingHTTPServer REST 服务
└── tests/                    # 7 个模块单测 + 1 个端到端集成测试（共 48 项测试）
```

## 快速验证（本地 Python 3.11+）

```bash
# 运行全部单元测试与端到端测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行标准示例与异常降级示例
PYTHONPATH=src python3 -m study_camp_rank.cli demo
PYTHONPATH=src python3 -m study_camp_rank.cli degraded

# 启动 HTTP 服务（默认端口 8000，或由 Compose 映射至宿主机 18712）
PYTHONPATH=src python3 -m study_camp_rank.server --host 127.0.0.1 --port 8000
```

## 容器化部署

```bash
docker compose up --build -d
curl -s http://127.0.0.1:18712/healthz
```

## 主要 HTTP 接口

- `GET /healthz`：健康检查与当前 WAL 模式、策略版本哈希
- `GET /routes`：查询服务支持的所有路由
- `POST /api/v1/camp/rerank`：提交研学营地列表与家长会话，返回打散重排与审计结果
- `POST /api/v1/camp/strategy/publish`：基于 `expected_version` 乐观锁发布新重排参数并广播 `config_hash`
- `POST /api/v1/camp/strategy/rollback`：基于 `expected_version` 回滚至历史修订版本
- `GET /api/v1/camp/archive/recent`：查询近期终排审计记录
