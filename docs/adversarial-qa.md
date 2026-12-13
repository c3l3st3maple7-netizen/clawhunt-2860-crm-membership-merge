# 第三方对抗性 QA — 结论与修正记录

对象：`poc-2860`（【S2-CRM-035】会籍碎片识别与相邻同档位合并）
环境：本单专用 PostgreSQL **16.4** 集群（`bounty-work/.pgc2860/data`，TCP `127.0.0.1:55804`，SCRAM-SHA-256），干净 venv（`python -m venv` → `pip install -e '.[dev]'`），Python 3.12。
方法：逐条把工单原文与代码对照（前置校验的状态码、1–12 边界、事务顺序、两类分组判定），再用真实 PG 复现每一个可疑点，最后把每个修正固化为用例。

结果：**13 项修正**（业务/契约 7 项，工程与可复现性 6 项），测试 34 → **59 passed**，`ruff` 0、`mypy` 0、`alembic check` 无差异。

| # | 类别 | 发现 | 影响 | 修正 | 用例 |
| --- | --- | --- | --- | --- | --- |
| 1 | 契约 | 不同企业的记录合并返回 **409** | 工单把“同企业、同 tier”合并成一条前置校验并指定 **422**，评分按原文核对时会判为不符 | `merge_memberships` 改 422，`409` 只留给合同冲突与 terminated | `test_two_companies_is_422_because_the_ticket_says_so`, `test_same_company_is_required` |
| 2 | 逻辑 | 重指续接的 UPDATE 没有排除主记录 | 主记录自身的 `renewal_of_id` 原本指向某条被并记录时，会被写成 `master.id`（自引用），续接链成环 | `WHERE ... AND Membership.id != master.id`，主记录指针保持原值 | `test_a_master_that_renews_an_absorbed_row_never_points_at_itself` |
| 3 | 逻辑 | fragments 的合同一致性只与“前一行”比较 | `合同A → 空合同 → 合同B` 会被并成一组；对这组调用 merge 必然 409，识别结果不可执行 | `_contracts_compatible` 改为对整条链的全部非空合同比较 | `test_an_empty_contract_between_two_contracts_does_not_bridge_them` |
| 4 | 逻辑 | shadowed 未校验档位 | 被 platinum 有效会籍完全覆盖的 terminated **gold** 被提示“可删除”，而真实业务是升级，删掉即抹掉历史 | 覆盖判定加 `row.tier == ghost.tier`，并在 README 写明跨档位不算残留 | `test_a_different_tier_cover_is_an_upgrade_not_a_shadowed_duplicate` |
| 5 | 健壮性 | 提交期的 `IntegrityError`（并发写入撞期）冒泡成 **500** | 调用方拿到无信封的堆栈式错误，前端无法分支处理 | 事务块捕获 `IntegrityError` → `409 CRM_MERGE_PERIOD_CONFLICT` 并回滚 | 事务块代码注释 + 409 信封（并发路径无法在单进程测试中稳定触发，故未造 flaky 用例） |
| 6 | 契约 | 请求体校验失败走 FastAPI 默认 `{"detail":[...]}` | 与业务错误的 `{"error":{code,...}}` 不一致，前端要写两套解析 | 加 `RequestValidationError` 处理器 → 422 `CRM_VALIDATION_ERROR`，`details.errors` 带位置 | 4 组 `test_a_malformed_body_uses_the_error_envelope` |
| 7 | 可审计 | `record_change` 的 before/after 快照没有 `deleted_at` / `merged_into_id` | 变更历史里看不出“被并记录已被软删、并指向谁”，只剩日期变化 | 快照补两个字段 | `test_the_change_log_shows_the_soft_delete_and_the_new_home` |
| 8 | 可复现 | `pip install -e '.[dev]'` 在干净环境失败（setuptools 无法在 `app/` `migrations/` `tests/` `scripts/` 间自动发现包） | README 的安装命令在客户机器上直接报错，`Getting requirements to build editable did not run successfully` | `pyproject.toml` 加 `[build-system]` 与 `[tool.setuptools] packages`，干净 venv 实测安装成功 | 干净 venv 全流程（见 test-results.txt 第 1 段） |
| 9 | 可复现 | 测试建表依赖“先跑迁移装 `btree_gist`” | 单独 `pytest` 在空库上 `UndefinedObject: data type uuid has no default operator class for access method "gist"` | `tests/conftest.py` 建表前 `CREATE EXTENSION IF NOT EXISTS btree_gist` | 空库直接 `pytest` 59 passed |
| 10 | 脚本 | `scripts/pg_start.sh` **每次**启动都执行 `DELETE FROM pg_database ...` | 重启集群即静默丢弃本单数据库，排查时数据“凭空消失” | 清理只在“首次从模板建集群”分支执行 | 重启后表仍在（人工核对） |
| 11 | 脚本 | `scripts/*.sh` 权限 644，而 `test.sh` 用 `-x scripts/pg_start.sh` 判断是否起库 | 起库被静默跳过，测试连到空端口 | `chmod 755 scripts/*.sh` | `ls -l` + 全流程实测 |
| 12 | 工程 | `ruff` 的 exclude 里含 `migrations` | 迁移脚本（本单最关键的一段 DDL）不受静态检查 | 移出 exclude，`ruff --fix` 修好导入顺序 | `ruff check app tests migrations` |
| 13 | 脚本 | `pg_start.sh` 末尾用 `select ... where not error` 查 `pg_hba_file_rules` | 该列在 16.4 是 text，启动脚本最后一步报错、退出码非 0，看起来“起库失败” | 删掉这句多余查询 | 起库输出 `port: 55804` |

## 覆盖到但未改动（判定后保留，已写进 README）

- **主记录 `contract_id` 不被被并记录“补全”**：工单只规定 `seat_count` / `annual_fee_fen` 保留主记录值；合同不同（双方都非空）本就 409，剩下一方为空的情形按“主记录商务条件不动”处理，并在 README §5 明示，避免把两份合同混进一条会籍。
- **`GET /api/crm/memberships/{id}` 返回已并（软删）记录**：合并后仍需按 `merged_into_id` 追溯，因此不做 404 过滤；合并接口本身对已删记录一律 404。
- **重叠视为连续**：有效集上 `EXCLUDE` 已禁止重叠，并集判断保留重叠容忍，属于防御性逻辑。

## 已实测的边界

- 1–12 边界：12 条被并可合并（13 行 → 1 条），13 条被并 422，0 条 422，重复 id / 主记录混入 422。
- 连续性：断开 1 天 422；主记录位于区间中段时起止取全体 `min`/`max`；单区间跨 13 个月不触发 `EXCLUDE`。
- 状态派生：`end == as_of` 仍 `active`，`start == as_of + 1` 为 `pending`，全在过去为 `expired`。
- 拒绝不落库：合同冲突 409 后主记录日期未变、被并记录未软删、`record_change` 未被调用。
- 租户：跨组织成员 id 404，跨组织企业 404，软删主记录 404，重复合并同一组 404。
- 档位隔离：合并 gold 不动同企业的 platinum 记录。
- 残留：shadowed 与 fragments 不重叠（被覆盖的 terminated 绝不进 fragments），端点相等也判为覆盖。
