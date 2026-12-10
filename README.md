# 砾岸刊务·研究期刊撤稿串联

砾岸刊务 6 人编辑组把论文、勘误和撤稿分别登记在不同表。缩略 DOI 录入错误时会串到同主题论文，撤稿后旧勘误仍被重复引用，编辑需要确认版本链和现行出处。

交接结果为带可引用编辑通知、受影响文章和当前采用状态的文献结果。

## 本地运行

使用 Python 3.11.2。应用只依赖标准库，SQLite 以 WAL 模式保存状态。
在新数据文件上运行演示。命令接受 JSON 文件，也可使用 `-` 从标准输入读取。

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app demo
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app --actor demo-viewer --role viewer search examples/after-query.json
python3 -m app deltas --limit 4
python3 -m unittest
```

正常样例首条结果为 `WT-500`。异常样例命令报告结构化输入错误。
可在已配置 pytest 的测试环境中运行 `pytest -q`。

## 业务流程

- 07:40 合并三种编辑单据与 DOI 对照。
- 08:00 查找 river silicate 的在用内容。
- 08:20 与有勘误但未撤稿的另一篇报告比较。
- 10:00 给 WT-500 新增调查撤稿通知。
- 10:10 旧勘误在普通检索中合并到撤稿入口。
- 10:20 文摘组用现行通知更新刊期索引。

## 交班单（换版采用率与派单）

刊务组更换撤稿目录后，交班单统计各版“查到出处”的查阅中最终采用出处的稿件：
每次有结果的查阅算一份稿件，同一次查阅采用两条出处仍只算一份采用稿。

```sh
export CATALOG_DB=data/handover.sqlite3
python3 -m app --role publisher --actor desk handover-seed          # 上版 2000/1、新版 2001/1 + 1 份待回执
python3 -m app --role editor --actor abstract-editor handover       # 读差值、升降与派单意见
python3 -m app --role publisher --actor desk handover-intake examples/handover-intake.json --key intake-1
python3 -m app --role publisher --actor desk handover-receipt examples/handover-receipt.json --key receipt-1
```

`handover` 返回精确比例差值（初始场景为 `-1/4002000`，即新版 `1/2001` 低于上版
`1/2000`，趋势“下降”）。新版那份只登记打开出处的稿件在回执齐前，派单意见为
“等回执”；复核席接件记录固定写“本班复核”。回执齐全后：采用率低于上版写
“送复核”，持平或回升写“免复核”（采用回执补登为采用时，第二版变为两份采用稿，
差值 `1999/4002000`、趋势“上升”，意见“免复核”）。回执以 `receipt_id` 幂等，
两人并发重试同一张回执只生效一次；交班单在单个读事务内生成，差值与派单意见
始终对应同一刻登记。HTTP 对应 `GET /v1/handover` 与
`POST /v1/handover/seed|lookups|receipts|seat-intake`，详见 [HTTP 字段](docs/http.md)。

## HTTP 服务

通过环境变量传入三枚不同、长度至少 24 位的 ASCII 令牌。
`viewer` 可查询和反馈，`editor` 可导入和预演，`publisher` 可发布、回滚和审计。
`CATALOG_DB` 指定本地 SQLite 文件。`CATALOG_PORT` 可覆盖 Compose 的宿主机端口。

```sh
export CATALOG_VIEWER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_EDITOR_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_PUBLISHER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
docker compose up --build -d
```

默认 Compose 端口为 19841，健康检查为 `/healthz`。本地可运行 `python3 -m app serve --seed`。
可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。

## 目录结构

```text
app/                  Python 应用入口、命令和 HTTP 服务
  access.py           三角色授权与请求身份
  cli*.py             JSON 子命令、输入解析和错误退出
  http_api.py         ThreadingHTTPServer 与请求并发上限
  protocol.py         版本化 HTTP 路由及 JSON 请求边界
  db.py / schema.py   SQLite WAL 初始化、事务和表约束
  inventory.py        有序输入、软撤回与草稿快照
  postings.py         版本化倒排词项及增量更新
  releases.py         发布代次、校验与回滚
  release_checks.py   样例预演及校验签名
  search.py           请求读取固定代次并分发给领域引擎
  mutations.py        在同一事务内执行领域操作和重新发布
  feedback.py        曝光与反馈登记
  journal.py         幂等回执和审计事件
  handover.py        换版交班单：采用率精确差值、派单状态机、幂等回执与复核席接件
  handover_sheet.py  交班单公共接口的兼容转发模块
  domain/            本业务查询、写入规则与演示数据
    contracts.py    项目约定、演示数据和可用操作
    engine.py       在线检索、推荐或答案选择
    workflow.py     业务变更校验及生成记录变更
    editorial.py     查询和写入共用的业务规则
tests/               unittest 业务规则、并发、发布与端到端测试
examples/            正常查询、异常查询和上线操作 JSON
docs/                HTTP 合约和发布运行说明
Dockerfile           固定到 Python 3.11.2 的基础镜像
compose.yaml         API 服务和 SQLite 命名卷
requirements.txt     空依赖清单
pyproject.toml       工程元数据和可选 pytest 发现配置
```
