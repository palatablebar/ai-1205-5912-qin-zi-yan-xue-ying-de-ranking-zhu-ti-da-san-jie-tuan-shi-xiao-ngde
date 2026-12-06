# 架构与核心设计 · 亲子研学营地精排与主题打散截团时效重排（`study_camp_rank`）

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `camp_profile_encoder` | 适龄段、研学主题别名、余位及截团时间戳规范化与空列表保护（无上游依赖） | `src/study_camp_rank/camp_profile_encoder/contracts.py` `src/study_camp_rank/camp_profile_encoder/camp_parser.py` `src/study_camp_rank/camp_profile_encoder/service.py` | `tests/test_camp_profile_encoder.py` |
| `parent_click_estimator` | 家长点击率+成团转化率估计、IPS 位置纠偏、Max-Shifted Softmax 与 OOD 拒识（依赖 M1） | `src/study_camp_rank/parent_click_estimator/contracts.py` `src/study_camp_rank/parent_click_estimator/click_group_scorer.py` `src/study_camp_rank/parent_click_estimator/service.py` | `tests/test_parent_click_estimator.py` |
| `subject_scatter_guard` | 学科主题连续不连屏滑动打散窗，支持策略哈希切换时缓存失效（依赖 M1, M4, M5） | `src/study_camp_rank/subject_scatter_guard/contracts.py` `src/study_camp_rank/subject_scatter_guard/subject_scatter.py` `src/study_camp_rank/subject_scatter_guard/service.py` | `tests/test_subject_scatter_guard.py` |
| `cutoff_boost_timer` | 半开报名截团窗口 `[open, cutoff)` 过滤、临近成团余位提权及缓存版本失效（依赖 M1, M2） | `src/study_camp_rank/cutoff_boost_timer/contracts.py` `src/study_camp_rank/cutoff_boost_timer/cutoff_timer.py` `src/study_camp_rank/cutoff_boost_timer/service.py` | `tests/test_cutoff_boost_timer.py` |
| `group_seat_conserver` | 各研学主题推荐槽位最大余额法分配，确保目标配额守恒（依赖 M1, M4） | `src/study_camp_rank/group_seat_conserver/contracts.py` `src/study_camp_rank/group_seat_conserver/seat_allocator.py` `src/study_camp_rank/group_seat_conserver/service.py` | `tests/test_group_seat_conserver.py` |
| `camp_strategy_store` | SQLite WAL `BEGIN IMMEDIATE` 乐观锁策略发版/回滚、连续异常熔断确认，广播 `config_hash` 至 M3/M4/M7（依赖 `core`, M3, M4, M7） | `src/study_camp_rank/camp_strategy_store/contracts.py` `src/study_camp_rank/camp_strategy_store/strategy_wal_store.py` `src/study_camp_rank/camp_strategy_store/circuit_breaker.py` `src/study_camp_rank/camp_strategy_store/service.py` | `tests/test_camp_strategy_store.py` |
| `camp_rank_archive` | 终排清单、截团提权与配额守恒审计档案持久化及原子 JSON 快照导出（依赖 `core`, M1, M3, M4, M5） | `src/study_camp_rank/camp_rank_archive/contracts.py` `src/study_camp_rank/camp_rank_archive/archive_journal.py` `src/study_camp_rank/camp_rank_archive/service.py` | `tests/test_camp_rank_archive.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 半开报名截团区间 `[open, cutoff)`：`now == cutoff_ts` 与 `now < open_ts` 严格拦截剔除，防止临界过期营地误推 | `src/study_camp_rank/cutoff_boost_timer/cutoff_timer.py:34` | `tests/test_cutoff_boost_timer.py::TestCutoffBoostTimer::test_half_open_boundary_excludes_exact_cutoff_and_not_open` |
| INV-02 | 推荐槽位最大余额法（Hamilton/Hare-Niemeyer）：对余数排序补齐并支持上限松弛，严格保障各主题分配槽位之和等于目标配额 | `src/study_camp_rank/group_seat_conserver/seat_allocator.py:22` | `tests/test_group_seat_conserver.py::TestGroupSeatConserver::test_largest_remainder_exact_quota_conservation` |
| INV-03 | SQLite WAL `BEGIN IMMEDIATE` 乐观锁修订控制：发版与回滚必须携带最新 `expected_version`，过期版本抛出 `OptimisticLockError`（HTTP 409） | `src/study_camp_rank/camp_strategy_store/strategy_wal_store.py:149` | `tests/test_camp_strategy_store.py::TestCampStrategyStore::test_optimistic_lock_rejects_stale_publish_version` |
| INV-04 | 局部极值平移 Softmax：按 `logit/T - max(logit/T)` 平移后再指数归一化，避免极大正值溢出和极小负值下溢为 NaN | `src/study_camp_rank/parent_click_estimator/click_group_scorer.py:44` | `tests/test_parent_click_estimator.py::TestParentClickEstimator::test_local_max_shifted_softmax_handles_extreme_logits` |
| INV-05 | 空列表与脏数据防御：空列表、`None`、`NaN`/`Inf`、负余位、倒挂起止时间返回受控降级批次与结构化诊断，不抛未捕获异常 | `src/study_camp_rank/camp_profile_encoder/camp_parser.py:110` | `tests/test_camp_profile_encoder.py::TestCampProfileEncoder::test_empty_and_none_list_guard` |
| INV-06 | 温度缩放校准与 OOD 拒识：基于价格、质量与年龄段偏移 Z 分数识别分布外异常营地，回落到保守先验分并限制提权幅度 | `src/study_camp_rank/parent_click_estimator/click_group_scorer.py:73` | `tests/test_parent_click_estimator.py::TestParentClickEstimator::test_ood_rejection_and_temperature_clamping` |
| INV-07 | IPS 曝光位置纠偏与倾向度下界截断：`propensity = max(p(pos), min_propensity_clip)` 并辅以 SNIPS 归一，避免深位候选权重方差爆炸 | `src/study_camp_rank/parent_click_estimator/click_group_scorer.py:32` | `tests/test_parent_click_estimator.py::TestParentClickEstimator::test_ips_position_debiasing_clip_prevents_explosion` |
| INV-08 | 策略 `config_hash` 跨模块广播与失效：M6 发版/回滚/熔断后即时向 M3(`subject_scatter_guard`)、M4(`cutoff_boost_timer`)、M7(`camp_rank_archive`) 广播新哈希并清空旧缓存 | `src/study_camp_rank/camp_strategy_store/service.py:32` | `tests/test_camp_strategy_store.py::TestCampStrategyStore::test_publish_broadcasts_new_config_hash_to_three_modules` |
| INV-09 | 不可报名营地隔离：已截团/未开团/售罄营地在精排前剔除，不参与打分且不计入 `ood_ratio` 熔断统计 | `src/study_camp_rank/parent_click_estimator/click_group_scorer.py:95` | `tests/test_parent_click_estimator.py::TestEstimatorPrecisionExclusion::test_expired_and_sold_out_excluded_from_scores_and_ood_ratio` |
| INV-10 | 熔断连续异常确认：单次异常不切全局兜底，仅当本次会话连续异常数达标才切换；健康会话复位计数，重复触发幂等且并发安全 | `src/study_camp_rank/camp_strategy_store/circuit_breaker.py:18` | `tests/test_camp_strategy_store.py::TestCircuitBreakerDebounce::test_consecutive_anomalies_confirm_single_fallback_revision` |
| INV-11 | 单版本榜单一致性：同一请求的打分、重排、归档使用同一策略快照；归档记录并可导出该榜单实际采用的 `config_hash`/`strategy_revision` | `src/study_camp_rank/cli.py:93` | `tests/test_end_to_end.py::TestConcurrentPublishConsistency::test_slate_and_archive_share_one_version_under_concurrent_publish` |
