# 系统设计文档 · 亲子研学营地精排与主题打散截团时效重排（`study_camp_rank`）

## 1. 系统定位与架构概览

- **领域**：AI/ML - 搜索与推荐
- **运行栈**：Python 3.11 纯标准库（零第三方依赖）+ SQLite WAL
- **业务对象与输出**：对象：家长周末亲子研学营地列表与主题打散及截团倒计时；结果：学科主题不连屏且含余位成团提权的营地终排单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| `camp_profile_encoder` | 适龄段、研学主题别名、余位及截团时间戳规范化与空列表保护（无上游依赖） | 模块门面 `service.py` | `src/study_camp_rank/camp_profile_encoder/contracts.py` `src/study_camp_rank/camp_profile_encoder/camp_parser.py` `src/study_camp_rank/camp_profile_encoder/service.py` | `tests/test_camp_profile_encoder.py` |
| `parent_click_estimator` | 家长点击率+成团转化率估计、IPS 位置纠偏、Max-Shifted Softmax 与 OOD 拒识（依赖 M1） | 模块门面 `service.py` | `src/study_camp_rank/parent_click_estimator/contracts.py` `src/study_camp_rank/parent_click_estimator/click_group_scorer.py` `src/study_camp_rank/parent_click_estimator/service.py` | `tests/test_parent_click_estimator.py` |
| `subject_scatter_guard` | 学科主题连续不连屏滑动打散窗，支持策略哈希切换时缓存失效（依赖 M1, M4, M5） | 模块门面 `service.py` | `src/study_camp_rank/subject_scatter_guard/contracts.py` `src/study_camp_rank/subject_scatter_guard/subject_scatter.py` `src/study_camp_rank/subject_scatter_guard/service.py` | `tests/test_subject_scatter_guard.py` |
| `cutoff_boost_timer` | 半开报名截团窗口 `[open, cutoff)` 过滤、临近成团余位提权及缓存版本失效（依赖 M1, M2） | 模块门面 `service.py` | `src/study_camp_rank/cutoff_boost_timer/contracts.py` `src/study_camp_rank/cutoff_boost_timer/cutoff_timer.py` `src/study_camp_rank/cutoff_boost_timer/service.py` | `tests/test_cutoff_boost_timer.py` |
| `group_seat_conserver` | 各研学主题推荐槽位最大余额法分配，确保目标配额守恒（依赖 M1, M4） | 模块门面 `service.py` | `src/study_camp_rank/group_seat_conserver/contracts.py` `src/study_camp_rank/group_seat_conserver/seat_allocator.py` `src/study_camp_rank/group_seat_conserver/service.py` | `tests/test_group_seat_conserver.py` |
| `camp_strategy_store` | SQLite WAL `BEGIN IMMEDIATE` 乐观锁策略发版/回滚，广播 `config_hash` 至 M3/M4/M7（依赖 `core`, M3, M4, M7） | 模块门面 `service.py` | `src/study_camp_rank/camp_strategy_store/contracts.py` `src/study_camp_rank/camp_strategy_store/strategy_wal_store.py` `src/study_camp_rank/camp_strategy_store/service.py` | `tests/test_camp_strategy_store.py` |
| `camp_rank_archive` | 终排清单、截团提权与配额守恒审计档案持久化及原子 JSON 快照导出（依赖 `core`, M1, M3, M4, M5） | 模块门面 `service.py` | `src/study_camp_rank/camp_rank_archive/contracts.py` `src/study_camp_rank/camp_rank_archive/archive_journal.py` `src/study_camp_rank/camp_rank_archive/service.py` | `tests/test_camp_rank_archive.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 半开时间与数值区间边界 | 半开报名截团区间 `[open | cutoff)`：`now == cutoff_ts` 与 `now < open_ts` 严格拦截剔除，防止临界过期营地误推 | `src/study_camp_rank/cutoff_boost_timer/cutoff_timer.py:34` | `tests/test_cutoff_boost_timer.py::TestCutoffBoostTimer::test_half_open_boundary_excludes_exact_cutoff_and_not_open` |
| 离散配额舍入守恒分配 | 推荐槽位最大余额法（Hamilton/Hare-Niemeyer）：对余数排序补齐并支持上限松弛 | 严格保障各主题分配槽位之和等于目标配额 | `src/study_camp_rank/group_seat_conserver/seat_allocator.py:22` | `tests/test_group_seat_conserver.py::TestGroupSeatConserver::test_largest_remainder_exact_quota_conservation` |
| 并发更新乐观锁冲突拦截 | 边界输入与退化状态处理（并发更新乐观锁冲突拦截） | SQLite WAL `BEGIN IMMEDIATE` 乐观锁修订控制：发版与回滚必须携带最新 `expected_version`，过期版本抛出 `OptimisticLockError`（HTTP 409） | `src/study_camp_rank/camp_strategy_store/strategy_wal_store.py:149` | `tests/test_camp_strategy_store.py::TestCampStrategyStore::test_optimistic_lock_rejects_stale_publish_version` |
| 极端得分数值溢出稳定性 | 局部极值平移 Softmax：按 `logit/T - max(logit/T)` 平移后再指数归一化 | 避免极大正值溢出和极小负值下溢为 NaN | `src/study_camp_rank/parent_click_estimator/click_group_scorer.py:44` | `tests/test_parent_click_estimator.py::TestParentClickEstimator::test_local_max_shifted_softmax_handles_extreme_logits` |
| 空集与零正样本安全评测 | 空列表与脏数据防御：空列表、`None`、`NaN`/`Inf`、负余位、倒挂起止时间返回受控降级批次与结构化诊断 | 不抛未捕获异常 | `src/study_camp_rank/camp_profile_encoder/camp_parser.py:110` | `tests/test_camp_profile_encoder.py::TestCampProfileEncoder::test_empty_and_none_list_guard` |
| 置信度校准与分布外拒识 | 温度缩放校准与 OOD 拒识：基于价格、质量与年龄段偏移 Z 分数识别分布外异常营地 | 回落到保守先验分并限制提权幅度 | `src/study_camp_rank/parent_click_estimator/click_group_scorer.py:73` | `tests/test_parent_click_estimator.py::TestParentClickEstimator::test_ood_rejection_and_temperature_clamping` |
| 多路异构分数融合与位置纠偏 | IPS 曝光位置纠偏与倾向度下界截断：`propensity = max(p(pos) | min_propensity_clip)` 并辅以 SNIPS 归一，避免深位候选权重方差爆炸 | `src/study_camp_rank/parent_click_estimator/click_group_scorer.py:32` | `tests/test_parent_click_estimator.py::TestParentClickEstimator::test_ips_position_debiasing_clip_prevents_explosion` |
| 版本与参数变更缓存自动失效 | 边界输入与退化状态处理（版本与参数变更缓存自动失效） | 策略 `config_hash` 跨模块广播与失效：M6 发版/回滚/熔断后即时向 M3(`subject_scatter_guard`)、M4(`cutoff_boost_timer`)、M7(`camp_rank_archive`) 广播新哈希并清空旧缓存 | `src/study_camp_rank/camp_strategy_store/service.py:32` | `tests/test_camp_strategy_store.py::TestCampStrategyStore::test_publish_broadcasts_new_config_hash_to_three_modules` |
| 已截团/售罄营地误入精排与熔断 | 不可报名营地虚高评分、刷高 `ood_ratio` 误触全局降级 | 精排前按 `[open, cutoff)` 与余位剔除，只对可报名候选打分与统计 OOD，提前剔除项统一落入 `excluded_items` | `src/study_camp_rank/parent_click_estimator/click_group_scorer.py:95` | `tests/test_parent_click_estimator.py::TestEstimatorPrecisionExclusion::test_expired_and_sold_out_excluded_from_scores_and_ood_ratio` |
| 熔断抖动与单次异常误切 | 单次异常即永久降级，拖累后续健康会话；并发触发撞乐观锁 | 连续异常确认：`ensure_conservative_fallback` 仅在连续 N 个异常会话后切换，健康会话复位，重复触发幂等且重读版本重试 | `src/study_camp_rank/camp_strategy_store/circuit_breaker.py:18` | `tests/test_camp_strategy_store.py::TestCircuitBreakerDebounce::test_consecutive_anomalies_confirm_single_fallback_revision` |
| 并发发版下榜单版本漂移 | 同一榜单打分/重排/归档跨版本，归档拒绝或记录错版本 | 请求开始时取一份不可变策略快照，M2/M4/M5/M3 用同一快照执行；归档显式传入该榜单实际 `config_hash`/`strategy_revision` | `src/study_camp_rank/cli.py:93` | `tests/test_end_to_end.py::TestConcurrentPublishConsistency::test_slate_and_archive_share_one_version_under_concurrent_publish` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
