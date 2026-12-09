# 砾桥机协·加工询价台

砾桥机协的采购员把小批机加工单按图面装夹、精度和证书匹配给外协商。扩召工艺需供应商能力证明，可用评估分钟会随锁定、取消和停接事件实时调整。

交接结果为带匹配证据、装夹方式及有限报价窗口凭证的外协询价单。

## 本地运行

使用 Python 3.11.2。应用只依赖标准库，SQLite 以 WAL 模式保存状态。
在新数据文件上运行演示。命令接受 JSON 文件，也可使用 `-` 从标准输入读取。

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app demo
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app --actor demo-viewer --role viewer coverage examples/coverage-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app --actor demo-viewer --role viewer search examples/after-query.json
python3 -m app deltas --limit 4
python3 -m unittest
```

正常样例首条结果为 `V-MILL`。异常样例命令报告结构化输入错误。
可在已配置 pytest 的测试环境中运行 `pytest -q`。

## 业务流程

- 07:55 收到连接座外协图，登记最大毛坯和 20 微米要求。
- 08:05 查询直接铣削、可换轴和批准工艺三类供应商。
- 08:10 查看证书有效期和该日报价评估分钟。
- 08:15 锁定供应点的报价产能，避免双份询价占同一窗口。
- 09:00 供应点停接时从询价候选中移除，采购员改查次选。
- 09:30 取消不用的报价窗口，仍有效的分钟随取消归还。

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

默认 Compose 端口为 19808，健康检查为 `/healthz`。本地可运行 `python3 -m app serve --seed`。
可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。

### 覆盖摘要与报价窗口

采购主管在同一时段连发一批相同外协询价前，用 `coverage` 先核对全部合格供应点还能开出多少个独立报价窗口：逐点取该 `ops-*` 时段班时分钟，减去当前时刻仍有效锁定占用的分钟（取消/过期锁定自动归还），每 30 分钟计一个窗口、不足 30 分钟不计；窗口总数为各点之和，供应点数只统计至少有一个窗口的点。计算遍历本次生效代次的完整目录快照（不截断 top-N，后排合格点不丢），并在单个只读事务内固定代次与校验和；发布切换要么完整生效，失败则保留旧版完整摘要，不会混入两版供应点。取消锁定后的下一次读取即反映归还分钟，停接（suspended）点不再计入。4200 家供应点、18 个并发读取下每次覆盖计算不超过 450 毫秒（进程内按 `(generation, query)` 有界缓存，代次切换即失效）。

```sh
python3 -m app --role viewer coverage examples/coverage-query.json
curl -sS -H "Authorization: Bearer $CATALOG_VIEWER_TOKEN" -H 'Content-Type: application/json' \
  --data @examples/coverage-query.json http://127.0.0.1:19808/v1/coverage
```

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
  search.py           请求读取固定代次并分发给领域引擎、快照与覆盖结果缓存
  coverage.py         覆盖摘要的应用层再导出入口
  mutations.py        在同一事务内执行领域操作和重新发布
  feedback.py        曝光与反馈登记
  journal.py         幂等回执和审计事件
  domain/            本业务查询、写入规则与演示数据
    contracts.py    项目约定、演示数据和可用操作
    engine.py       在线检索、推荐或答案选择
    coverage.py     全目录 30 分钟报价窗口覆盖聚合
    workflow.py     业务变更校验及生成记录变更
    capability.py    查询和写入共用的业务规则
tests/               unittest 业务规则、并发、发布与端到端测试
examples/            正常查询、异常查询、覆盖摘要和上线操作 JSON
docs/                HTTP 合约和发布运行说明
Dockerfile           固定到 Python 3.11.2 的基础镜像
compose.yaml         API 服务和 SQLite 命名卷
requirements.txt     空依赖清单
pyproject.toml       工程元数据和可选 pytest 发现配置
```
