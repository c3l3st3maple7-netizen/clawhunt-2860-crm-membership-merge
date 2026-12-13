# 【S2-CRM-035】会员空间平台 · 会籍碎片记录识别与相邻同档位会籍合并

把“按月拆碎、重复残留”的会籍数据变回一份可核对的连续会籍：识别接口分出 **fragments**（首尾相接、可合成的多条有效会籍）与 **shadowed**（被有效会籍完全覆盖的 terminated 残留，只提示不自动处理）；合并接口在一个事务里锁行、软删除被并记录、再把主记录区间拉通，**且不触发 `EXCLUDE` 约束**。

- 技术栈：Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16（`btree_gist` 用于 `EXCLUDE` 约束）
- 交付：`app/`（接口、service、状态派生、IAM 桩、变更历史桩）、`migrations/versions/`（含 `EXCLUDE USING gist` 与 `CREATE EXTENSION IF NOT EXISTS btree_gist`）、`tests/`（**59 个用例**）、`.github/workflows/ci.yml`、`docs/test-results.txt`、本 README（两类分组判定规则）
- 数据：全部为虚构企业、虚构合同号与虚构日期，无真实个人信息，交付物中不出现客户名称

## 1. 一页结论

| 验收标准 | 实现位置 | 测试 |
| --- | --- | --- |
| AC1 12 条首尾相接的月度会籍合并为 1 条，起止为首条 `start_date` 与末条 `end_date`，`status` 重新派生正确 | `merge_memberships`：`new_start=min`、`new_end=max`、`derives_status` | `test_twelve_monthly_rows_merge_into_one`、`test_twelve_duplicates_is_allowed_and_thirteen_is_not` |
| AC2 中间断开 1 天返回 422 `CRM_MERGE_NOT_CONTIGUOUS` | `_union_is_continuous`（按 `start` 排序后逐段检查 `next.start <= prev.end + 1 day`） | `test_a_one_day_gap_is_refused_with_CRM_MERGE_NOT_CONTIGUOUS`、`test_a_one_day_gap_breaks_the_fragment` |
| AC3 原 `renewal_of_id` 指向被合并记录的续约会籍，合并后指向主记录 | `UPDATE crm_membership SET renewal_of_id = master WHERE renewal_of_id IN (duplicates) AND id <> master` | `test_a_renewal_pointing_at_an_absorbed_row_now_points_at_the_master`、`test_a_master_that_renews_an_absorbed_row_never_points_at_itself` |
| AC4 shadowed 分组识别被有效会籍完全覆盖的 terminated 记录 | `detect_duplicates`：`cover.tier = ghost.tier AND cover.start <= ghost.start AND ghost.end <= cover.end` | `test_shadowed_reports_a_terminated_record_covered_by_an_effective_one`、`test_an_exactly_equal_effective_row_shadows_the_terminated_one` |

实测（PostgreSQL **16.4**，TCP + SCRAM-SHA-256，本单专用集群 `127.0.0.1:55804`；同一结果在干净 venv 中复现）：

```
postgres: PostgreSQL 16.4 on x86_64-pc-linux-gnu ...
excl_crm_membership_effective_period | EXCLUDE USING gist (company_id WITH =, tier WITH =, daterange(start_date, end_date, '[]'::daterange) WITH &&) WHERE ((deleted_at IS NULL) AND ((status)::text <> 'terminated'::text))
No new upgrade operations detected.          # alembic check
All checks passed!                           # ruff check app tests migrations
Success: no issues found in 15 source files  # mypy app tests
59 passed                                    # pytest（含 alembic up/down/up 往返）
```

原始输出见 [`docs/test-results.txt`](docs/test-results.txt)，第三方对抗性 QA 结论见 [`docs/adversarial-qa.md`](docs/adversarial-qa.md)。

## 2. 两类分组的判定规则

| 分组 | 规则 | 代码 |
| --- | --- | --- |
| **fragments** | 同一企业、同一 `tier`；按 `start_date` 排序后相邻两条满足 `prev.end_date + 1 day == next.start_date`；`contract_id` 相同或至少一方为空，**且链内所有非空 `contract_id` 必须一致**（中间一条空合同不能把两个不同合同接在一起——那样识别出来的一组合并时必然 409）；只处理 `status IN ('pending','active','expired')` 且未软删除的记录（“有效会籍”指未被终止，历史区间的碎片同样要合并，否则导入的往年数据永远修不回来） | `_chains` + `_contracts_compatible` |
| **shadowed** | `status='terminated'` 且区间被**同企业、同一 `tier`** 的另一条有效会籍完全覆盖（含端点）。跨档位覆盖是升级而不是重复录入，提示删除会删掉真实历史，因此不列入 | `detect_duplicates`；只提示，不提供自动删除接口 |

碎片分组是**链**而不是两两配对：3 条首尾相接的月度记录输出 1 组含 3 个 id，`count` 与合并区间（`min start`/`max end`）一并返回，前端可直接渲染“合并这 3 条”。

## 3. 合并的事务顺序（本单最关键的一处）

```text
BEGIN
  SELECT ... FOR UPDATE ORDER BY id            -- 固定锁序，两笔合并排队而不死锁
  校验：同企业 422 / 同 tier 422 / 含 terminated 409 / 合同冲突 409 / 区间不连续 422
  UPDATE 被并记录 SET merged_into_id=master, deleted_at=now()   -- ① 先移出有效集
  FLUSH                                                          -- ② 让 EXCLUDE 立即看到删除
  UPDATE 主记录 SET start_date=min, end_date=max, status=派生值   -- ③ 再拉通区间
  UPDATE 续约会籍 SET renewal_of_id=master WHERE id <> master     -- ④ 不写自引用
  record_change(action=merge) × 每条记录（共用 operation_id）
COMMIT（失败时回滚并返回 409 CRM_MERGE_PERIOD_CONFLICT）
```

`EXCLUDE USING gist (company_id WITH =, tier WITH =, daterange(start_date, end_date, '[]') WITH &&) WHERE (deleted_at IS NULL AND status <> 'terminated')` 保证“同企业同档位的有效会籍不会重复覆盖同一天”。因此 ③ 必须在 ① 之后：先拉通主记录会与尚未删除的重复记录重叠而被数据库拒绝。测试 `test_the_exclusion_constraint_blocks_a_double_declared_day` 直接插入重叠行并断言 `IntegrityError`，`test_the_exclusion_constraint_ignores_terminated_rows` 证明残留行不受约束限制，`test_twelve_duplicates_is_allowed_and_thirteen_is_not` 证明 12 条上限的合并不会误触约束。

`status` 派生：`start > as_of` → `pending`；`end < as_of` → `expired`；否则 `active`（边界含端：`end == as_of` 仍是 active，`start == as_of + 1` 才是 pending）。`as_of` 取 `CRM_AS_OF`（未设则当天），合并后重算主记录，不沿用旧值。

## 4. 接口

```text
GET  /api/crm/companies/{company_id}/memberships/duplicates
  -> {"company_id","as_of",
      "fragments":[{"tier","membership_ids","start_date","end_date","count"}],
      "shadowed":[{"id","covered_by_id","tier","start_date","end_date"}]}

POST /api/crm/memberships/merge
     {"master_id","duplicate_ids":[1..12],"confirm":true}
  -> {"master","merged_ids","status","operation_id","repointed":{"renewals"}}

GET  /api/crm/memberships/{id}     -- 含已并记录，便于审计追踪 merged_into_id
```

错误码（全部为统一信封 `{"error":{"code","message","details"}}`，含请求体校验 422）：

| HTTP | code | 触发 |
| --- | --- | --- |
| 422 | `CRM_MERGE_NOT_SAME_COMPANY` / `CRM_MERGE_NOT_SAME_TIER` | 前置校验：全部记录须同企业、同档位（本单原文把两者并入同一条 422） |
| 422 | `CRM_MERGE_NOT_CONTIGUOUS` | 日期区间并集不连续 |
| 422 | `CRM_MERGE_CONFIRM_REQUIRED` / `CRM_MERGE_DUPLICATE_COUNT_INVALID` / `CRM_MERGE_DUPLICATE_IDS_INVALID` / `CRM_MERGE_MASTER_IN_DUPLICATES` | `confirm` 缺失、`duplicate_ids` 不在 1–12、重复 id、主记录混入被并列表 |
| 422 | `CRM_VALIDATION_ERROR` | 请求体不符合 schema（`details.errors` 逐条给出位置） |
| 409 | `CRM_MERGE_CONTRACT_CONFLICT` | 两条记录 `contract_id` 都非空且不同 |
| 409 | `CRM_MERGE_TERMINATED` | 任一记录为 terminated |
| 409 | `CRM_MERGE_PERIOD_CONFLICT` | 事务提交期与并发写入撞期（数据库约束的最后一道判定） |
| 403 | `PERMISSION_DENIED` | 缺少 `crm.membership.merge`（`details.required_permission`） |
| 401 / 400 | `UNAUTHENTICATED` / `ORG_REQUIRED` / `ORG_INVALID` | IAM 桩解析出的调用方信息 |
| 404 | `CRM_MEMBERSHIP_NOT_FOUND` / `CRM_COMPANY_NOT_FOUND` | 不存在、跨租户或已软删除 |

## 5. 关键取舍

1. **区间连续性用并集判断，而不是两两相邻**：排序后合并区间，出现 `gap > 1 day` 即拒绝；重叠视为连续（数据库约束下有效集内不会出现重叠，但逻辑上仍成立）。主记录可以位于区间中段，起止仍取全体的 `min`/`max`。
2. **先软删再拉通**：把 `EXCLUDE` 约束当成契约而不是障碍；顺序写进 service 注释，避免后续维护者“优化”成一次 UPDATE 而引发 23P01。
3. **`seat_count` / `annual_fee_fen` 取主记录**：合并只改变时间范围，不改变商务条件；金额以“分”存整数，不做浮点运算。`contract_id` 也保持主记录原值（主记录为空时不借用被并记录的合同）。
4. **识别结果必须是可执行的合并**：fragments 里的每一组，直接拿去做 `POST /merge` 必须 200 —— 合同一致性因此按整条链检查，而不是只看相邻两条。
5. **续接指针只改别人、不改自己**：`renewal_of_id` 指向被并记录的续约会籍改指主记录；主记录自身的 `renewal_of_id` 不动，否则会写成自引用。
6. **`btree_gist` 扩展显式创建**：`uuid` 的 `=` 进入 GiST 索引需要该扩展，迁移第一句 `CREATE EXTENSION IF NOT EXISTS btree_gist`，客户自有库由 DBA 预装时为空操作；测试建表同样先装扩展，因此 `pytest` 单独在空库上也能跑。

## 6. 运行与复现

```sh
python3 -m pip install -e '.[dev]'      # 依赖集合完整，干净环境可直接安装
export DATABASE_URL='postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55804/qa_2860'
export CRM_AS_OF=2025-06-15             # 参考日；不设取当天

sh scripts/pg_start.sh                  # 本单专用 PostgreSQL 16.4 集群（127.0.0.1:55804）
python3 -m alembic upgrade head         # 3 张表 + EXCLUDE 约束
python3 -m alembic check                # No new upgrade operations detected.
python3 -m pytest -v                    # 59 passed
sh scripts/pg_stop.sh

sh scripts/test.sh                      # 起库 → 空库迁移 → ruff → mypy → pytest → 停库
```

CI（`.github/workflows/ci.yml`）：GitHub Actions 起 `postgres:16` 服务，执行 `install → server version → alembic upgrade head → alembic check → ruff → mypy → pytest`，每一步都是红绿判据。

## 7. 对接点

| 依赖工单 | 桩位置 | 替换方式 |
| --- | --- | --- |
| S2-IAM | `app/iam.py::principal_from_headers` | 换成 IAM 客户端，返回同一 `Principal`（`user_id` / `org_id` / `permissions`） |
| 企业变更历史 `record_change` | `app/changelog.py::record_change` | 保持签名，函数体换成写 `crm_change_log`；当前桩在内存里记录调用，测试据此断言“每条记录一行、共用 operation_id” |

## 8. 数据与安全

- 全部为虚构企业、虚构合同号（`HT-2025-001`）与虚构日期，无真实个人信息。
- 所有读写以 `X-Org-Id` 收口；跨租户 id 一律 404，合并前先查 `crm.membership.merge` 权限。
- 依赖仅 FastAPI / SQLAlchemy / psycopg / Alembic，无境外数据 SDK；无凭据入库，DSN 只从环境变量读取。
