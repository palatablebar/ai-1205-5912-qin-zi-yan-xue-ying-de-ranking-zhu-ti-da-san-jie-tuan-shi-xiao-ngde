# DATA-DICTIONARY：亲子研学营地精排数据字典

## 1. 营地候选记录字段（`NormalizedCampProfile`）

| 字段名 | 类型 | 单位/枚举 | 约束与说明 |
| :--- | :--- | :--- | :--- |
| `camp_id` | `string` | — | 非空唯一营地标识，重复项在 M1 阶段剔除 |
| `title` | `string` | — | 研学营地中文展示标题 |
| `subject_theme` | `string` | `astronomy` / `intangible_heritage` / `natural_history` / `field_robotics` / `marine_ecology` | 标准化后的学科主题编码 |
| `age_band` | `string` | `4-6` / `7-9` / `10-12` / `13-15` | 适龄儿童年龄段 |
| `remaining_seats` | `int` | 席位（人） | 须为 `>= 0` 的有限整数；为 `0` 时在 M4 标记为 `sold_out` |
| `min_group_size` | `int` | 人 | 最低成团人数门槛（`>= 1`） |
| `enrolled_count` | `int` | 人 | 当前已报名人数（`>= 0`） |
| `open_ts` / `open_epoch` | `string` / `float` | ISO-8601 UTC / 秒 | 报名开放起点，需满足 `open_epoch < cutoff_epoch` |
| `cutoff_ts` / `cutoff_epoch` | `string` / `float` | ISO-8601 UTC / 秒 | 半开截团上限，满足 `now >= cutoff_epoch` 即截团剔除 |
| `price_yuan` | `float` | 元（CNY） | 钳位于 `[1.0, 50000.0]`，超出参考分布将触发 OOD 校验 |
| `location_district` | `string` | 行政区 | 用于与家长检索区域进行同城匹配加分 |
| `instructor_rating` | `float` | `1.0 - 5.0` | 研学导师历史评分 |
| `base_quality` | `float` | `0.05 - 1.0` | 营地基础内容质量分 |
| `historical_ctr` | `float` | `0.001 - 0.99` | 历史曝光点击率 |
| `historical_group_cvr` | `float` | `0.001 - 0.99` | 历史点击后成团转化率 |
| `logged_position` | `int` | `>= 1` | 历史日志展示槽位，用于 IPS 倾向度纠偏 |

## 2. 家长检索会话字段（`ParentSessionContext`）

| 字段名 | 类型 | 说明 |
| :--- | :--- | :--- |
| `session_id` | `string` | 单次检索会话编号 |
| `parent_id` | `string` | 家长脱敏账号标识 |
| `child_age` | `int` | 参与营地儿童实际年龄（默认 8） |
| `preferred_age_band` | `string` | 自动或显式指定的目标年龄段 |
| `preferred_subjects` | `list[string]` | 家长偏好的标准学科主题列表 |
| `district` | `string` | 家长期望出发城区 |
| `budget_yuan` | `float` | 单次研学预算上限（元） |
| `query_now_ts` | `string` | 请求判定基准时刻（ISO-8601 UTC），用于 `[open, cutoff)` 截团计算 |
| `slate_size` | `int` | 本次需要输出的终排推荐槽位数量 |

## 3. 估计批次输出字段（`ParentClickEstimateBatch`）

| 字段名 | 类型 | 约束与说明 |
| :--- | :--- | :--- |
| `items` | `list[ParentClickEstimateItem]` | 仅包含可报名（`[open, cutoff)` 且 `remaining_seats > 0`）候选的打分结果 |
| `scored_count` / `unscored_count` | `int` | 参与精排 / 因不可报名被提前剔除的数量 |
| `unscored_profiles` | `list[NormalizedCampProfile]` | 已截团/未开团/售罄而被提前剔除的候选，供 M4 统一归档为排除项 |
| `ood_count` / `ood_ratio` | `int` / `float` | 仅在 `items` 上统计，不可报名候选不计入熔断占比 |
| `circuit_tripped` | `bool` | 可报名候选的 `ood_ratio > max_ood_ratio` 时置真，交由 M6 按连续异常确认后切换 |
| `degraded_reason` | `string` | `ood_ratio_circuit_tripped` / `no_bookable_candidates` 等受控降级原因 |

## 4. SQLite WAL 持久化表结构

| 表名 | 核心列 | 用途 |
| :--- | :--- | :--- |
| `camp_strategy_revisions` | `revision`, `strategy_name`, `config_hash`, `params_json`, `is_rollback`, `rollback_from_revision` | 保存不可变策略快照历史 |
| `camp_strategy_head` | `singleton_id (=1)`, `active_revision`, `active_config_hash`, `updated_at` | 乐观锁单行头指针，由 `BEGIN IMMEDIATE` 保护并发写入 |
| `camp_rank_archives` | `archive_id`, `session_id`, `config_hash`, `strategy_revision`, `allocated_total`, `degraded_mode`, `payload_json` | 每次终排执行的完整审计记录；`config_hash`/`strategy_revision` 为该榜单实际采用的版本，即使写入时全局头指针已推进 |
| `camp_audit_events` | `event_id`, `event_type`, `config_hash`, `detail_json`, `created_at` | 发版、回滚、哈希同步与归档事件流水 |

## 5. 样例数据集清单（`sample_data/`）

- `study_camp_catalog.json`：13 条真实周末研学营地记录（覆盖五大主题、临近截团成团及 `CAMP-EXP-901` 整点截团边界样本）。
- `parent_search_sessions.json`：2 组典型家长周末检索上下文。
- `dirty_camp_edge_cases.json`：空列表、`camp_id` 缺失、负余位、起止时间倒挂与超高溢价 OOD 异常样本集。
