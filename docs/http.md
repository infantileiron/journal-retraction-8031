# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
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
| GET | /v1/handover | 交班单：两版采用率、精确差值、升降与派单意见；可选 previous、current 版本代号 |
| POST | /v1/handover/seed | 载入 2000/2001 交班场景；可选 with_third |
| POST | /v1/handover/lookups | 批量登记“查到出处”的查阅/稿件 |
| POST | /v1/handover/receipts | 登记采用或放弃回执（receipt_id 幂等，并发重试只生效一次） |
| POST | /v1/handover/seat-intake | 复核席接件，接件措辞固定为“本班复核”（别名 /intake、/dispatch） |

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

## 交班单口径

- 分母 `lookups` 是每版“查到出处”的有结果查阅份数；一次查阅对应一份稿件。
- 分子 `adoptions` 是最终采用出处的稿件数；同一次查阅采用两条出处仍只计一份
  （`adopted_sources_total` 记录出处条数，不参与分子计数）。
- 采用率同时给出比例字符串（如 `1/2000`）与浮点 `rate`；差值 `delta` 为
  “新版 − 上版”，并给精确分数 `delta_ratio`（场景初值 `-1/4002000`）、
  `delta_numerator/denominator`，与纸本登记差距为 0（容差 1e-9）。
- `trend` 为 `下降`/`上升`/`持平`，`direction` 为 `down`/`up`/`flat`。
- `dispatch.opinion` 在尚有 `opened`（只打开出处）稿件时为“等回执”；回执齐全后
  按规则推导：新版率低于上版为“送复核”，持平或回升为“免复核”。
- `dispatch.seat.intake.label` 在席位接件后恒为“本班复核”；值班台只有一个复核席，
  重复接件幂等，占用中接第二件返回 409。
- 整张单在单个 SQLite 读事务内聚合，`dispatch.delta_ratio` 与顶层 `delta_ratio`
  来自同一快照，补登期间并发读到的差值与派单意见始终对应同一刻登记。
