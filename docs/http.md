# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/coverage | 同一询价 query 对象（或 `{"query": {...}}` 信封），返回全目录 30 分钟报价窗口覆盖摘要 |
| GET | /v1/coverage | `query` 参数为 URL 编码的询价 JSON，口径与 POST 相同 |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |

## 报价窗口覆盖摘要 `/v1/coverage`

采购主管在同一报价时段连发一批相同外协询价前，用本接口核对**全部合格供应点**还能开出多少个独立报价窗口。请求体与 `/v1/search` 的 query 完全相同（`process`、`material`、`dimensions_mm`、`tolerance_um`、`quantity`、`certificates`、`allow_alternatives`、`axis_locked`、`window`（`ops-*` 时段标识）和 `minute`）；POST 既接受 `{"query": {...}}` 信封，也接受裸 query 对象。兼容路径：`/v1/coverage-summary`、`/v1/coverage_summary`、`/v1/coverage/summary`、`/v1/window-coverage`、`/v1/windows/coverage`、`/v1/quote-windows`、`/v1/quotation-windows`、`/v1/supply-coverage`、`/v1/coverage/windows`。viewer 角色即可读取。

计数口径：

- 合格供应点 = 通过与在线检索完全相同的过滤（接单状态 `quoting`、站点 ACL、工艺路线、材料、公差、证书有效期、装夹包络）的全部 vendor 记录；逐条遍历本次生效代次的完整快照，不做 top-N 截断，因此目录后排的合格点不会遗漏。
- 某点的可用分钟 = 该 `window` 时段的班时分钟 `days[window]` 减去在 `minute` 时刻仍有效的锁定分钟（`kind=hold`、`state=held` 且 `start <= minute < expires`，按 vendor 汇总）。已取消（`cancelled`）或已过期的锁定不计，取消归还的分钟在下一次读取即体现。
- 每个完整 30 分钟块算一个独立报价窗口：`windows = free_minutes // 30`，不足 30 分钟的余数不计。
- 顶层 `total_windows`（别名 `window_count`、`windows`、`total_window_count`、`quotation_windows`、`coverage_windows`）是所有合格点窗口数之和；`covered_vendors`（别名 `vendor_count`、`covered_vendor_count`、`supply_point_count`、`supplier_count`、`covered_points`）只统计至少有一个窗口的点；`qualified_vendors` 是全部通过能力过滤的点数。
- `vendors` 给出每个合格点的 `id`、`site`、`route`、`gross_minutes`、`held_minutes`、`free_minutes`（别名 `available_minutes`）、`window_minutes`、`windows`（别名 `window_count`）、`covered` 与 `job_capacity_fits`，按窗口数降序、id 升序排列；`excluded` 与检索一样给出结构化排除原因计数。响应另带 `generation`、`revision`、`snapshot`，可复核实际使用的发布。

一致性与性能：

- 摘要在单个只读事务内固定当前 `live` 代次及其校验和复核过的快照，锁定记录来自同一快照；发布/回滚只原子切换 `live` 指针并新增代次，失败回滚保留旧版完整摘要，读取不会混入两版供应点。
- 同一 `(generation, query)` 的纯计算结果在进程内有界缓存；任何锁定取消或停接/恢复操作都会发布新代次，因此缓存键含 generation，不会读到旧锁定口径。
- 规模口径：4200 家供应点、18 个并发读取时，单次覆盖计算端到端耗时不超过 450 毫秒（实测稳态个位数毫秒，冷缓存突发约 100 毫秒内）。

```sh
curl -sS -H "Authorization: Bearer $CATALOG_VIEWER_TOKEN" \
  -H 'Content-Type: application/json' \
  --data @examples/coverage-query.json \
  http://127.0.0.1:19808/v1/coverage
python3 -m app --role viewer coverage examples/coverage-query.json
```

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。
