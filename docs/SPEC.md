# SPEC：亲子研学营地精排与主题打散截团时效重排规范

## 1. 业务目标与阶段定位

- **所属阶段**：精排重排与多样性-时效约束
- **处理对象**：家长周末亲子研学营地候选列表、实时剩余名额、成团门槛人数与截团时间戳
- **输出结果**：学科主题连续不连屏、含临近成团余位提权且排除已截团/售罄营地的终排推荐清单

## 2. 端到端重排流水线

1. **M1 营地画像编码 (`camp_profile_encoder`)**：
   - 将中文/英文主题别名映射至 `astronomy`、`intangible_heritage`、`natural_history`、`field_robotics`、`marine_ecology`。
   - 校验 `camp_id` 非空且不重复、`remaining_seats >= 0`、`open_ts < cutoff_ts`；对 `NaN`/`Inf` 数值执行边界钳位。
   - 空输入返回 `is_empty=True, degraded_mode=True` 的空批次对象。
2. **M2 家长点击与成团估计 (`parent_click_estimator`)**：
   - 先按 `[open, cutoff)` 与 `remaining_seats > 0` 判定可报名性；已截团、未开团、售罄营地在精排前即被剔除（`unscored_profiles`），**不参与打分，也不计入 `ood_ratio`**。
   - 使用截断逆倾向权重 `w_ips = 1 / max(p(pos), min_propensity_clip)` 消除历史曝光位置偏差。
   - 结合家长子女年龄段匹配、预算匹配与主题偏好计算原始 logit，按 `ood_z_threshold` 检出 OOD 异常项并置为保守先验。
   - 通过局部极值平移 Softmax 与温度系数 `temperature` 生成稳定概率分布。
   - `ood_ratio` 仅在可报名候选上统计；若 `ood_ratio > max_ood_ratio`，置 `circuit_tripped=True` 并交由 M6 按**连续异常会话数**确认后再切换保守策略。
   - 单次异常不切换全局策略；同一会话内对整批提权做保守折损（`total_boost` 缩减至 25%），仅影响当次榜单排序，后续健康会话仍走正常策略。
3. **M4 截团窗口与成团提权 (`cutoff_boost_timer`)**：
   - 按半开区间 `[open_epoch, cutoff_epoch)` 判定有效性：`now < open` 标记 `not_open`，`now >= cutoff` 标记 `expired`，`remaining_seats <= 0` 标记 `sold_out`。
   - M2 提前剔除的不可报名营地在此统一落入 `excluded_items`，保证审计排除清单完整。
   - 在 `urgent_horizon_sec` 内按剩余秒数线性计算临近截团提权；距成团门槛 `min_group_size - enrolled_count <= near_group_gap` 叠加成团冲刺提权。
   - 支持 `evaluate_batch_with_config` 以固定版本快照执行，避免并发发版污染同一榜单。
4. **M5 主题槽位配额守恒 (`group_seat_conserver`)**：
   - 采用最大余额法按主题权重与供给数分配 `target_total = min(slate_size, eligible_count)` 个槽位，当单主题上限导致未满额时逐轮松弛上限至实际可用供给，确保总分配数严格守恒。
5. **M3 学科主题打散 (`subject_scatter_guard`)**：
   - 依据 `scatter_window` 滑动历史窗抑制同主题连续出现，优先选择未违反窗口约束的最高分主题候选，在适龄段切换时给予 `age_band_diversity_bonus`。
   - 支持 `rerank_with_config` 以固定版本快照执行。
6. **M7 审计档案与原子快照 (`camp_rank_archive`)**：
   - 校验终排结果携带的 `config_hash` 与本榜单**实际采用的版本**一致后写入 SQLite WAL `camp_rank_archives` 表；`archive_rerank` 可显式传入 `config_hash` / `strategy_revision`，即使并发发版已推进全局头指针，归档仍记录该榜单实际使用的版本。
   - 支持通过 `tempfile + os.replace` 原子导出 JSON 快照，导出的 `config_hash`/`strategy_revision` 与归档一致，可直接查到实际采用的版本。
7. **M6 策略版本库与哈希广播 (`camp_strategy_store`)**：
   - 使用 `BEGIN IMMEDIATE` 与 `expected_version` 乐观锁执行策略发版、回滚与熔断降级，成功后同步向 M3、M4、M7 广播新 `config_hash`。
   - 熔断采用连续异常确认：`ensure_conservative_fallback` 仅在连续 `confirm_consecutive_sessions`（默认 2）个异常会话后切换，健康会话复位计数；已处于兜底策略时重复触发幂等、不再额外发版；并发触发时重读头指针重试，避免虚假 `OptimisticLockError`。

## 3. CLI 与 HTTP 接口规范

### CLI 子命令（`python -m study_camp_rank.cli`）

- `demo [--db-path PATH]`：运行标准周末研学营地目录重排演示。
- `degraded [--db-path PATH]`：运行空列表与异常脏数据降级韧性演示。
- `rerank-camps --catalog PATH [--session PATH] [--export-snapshot PATH] [--db-path PATH]`：执行离线 JSON 目录重排并可选原子导出快照。
- `update-strategy --expected-version N [--params-json JSON | --rollback-to REV] [--db-path PATH]`：执行策略发版或回滚并打印广播回执。

### HTTP 接口（`python -m study_camp_rank.server`）

- `GET /healthz`：返回服务状态、SQLite `journal_mode`、当前激活 `active_revision` 与 `config_hash`。
- `GET /routes`：返回全部接口路由目录。
- `POST /api/v1/camp/rerank`：接收 `{"camps": [...], "session": {...}}`，返回终排结果与审计摘要。
- `POST /api/v1/camp/strategy/publish`：乐观锁发版（版本冲突返回 HTTP 409）。
- `POST /api/v1/camp/strategy/rollback`：乐观锁回滚至指定历史版本（版本冲突返回 HTTP 409，目标不存在返回 HTTP 404）。
- `GET /api/v1/camp/archive/recent?limit=20`：分页查询近期终排审计档案。
