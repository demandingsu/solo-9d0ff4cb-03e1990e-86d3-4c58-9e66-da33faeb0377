# 长卷取景压条调度服务

拍摄长卷时压条会盖住部分画面。本服务把长卷划成至多 8 个待拍区，维护必须
压住的固定点（至多 8 个）和至多 8 个压条落点，记录每个落点压住哪些固定点、
遮住哪些区以及压条起始位置；在"一次只能把一根压条挪到空落点、拿起后各固定
点仍须有压条"的约束下，用 BFS 求拍齐所有待拍区所需挪动最少的方案，并把现场
挪动与拍清记录持久化到 SQLite。不合规的登记一律退回、不改动实况；按当前压条
和拍清记录随时重新规划，拍不齐时明确报无解并保留实况。

## 目录结构

```
app/
  planner.py   纯函数规划器：位掩码状态 + BFS 最短挪动序列，不接触数据库
  db.py        SQLite 存储层（scrolls / slots / moves / shots 四张表）
  schemas.py   Pydantic 请求与响应模型，含数量上限与基础校验
  main.py      FastAPI 路由、合规校验、演示数据播种
tests/
  test_planner.py      规划器单元测试（7 个）
  test_api.py          API 端到端测试（8 个，基于 TestClient + 临时 SQLite）
  test_concurrency.py  并发登记与一致性测试（6 个：交错挪动/拍清/重拍/取景）
  http_demo.py         对真实 uvicorn 的 HTTP 演练脚本
Dockerfile / docker-compose.yml / requirements.txt
```

## 用 Docker Compose 启动

```bash
docker compose up --build
```

- 服务： http://localhost:8000
- 接口文档（Swagger UI，可直接演示）： http://localhost:8000/docs
- OpenAPI 规范： http://localhost:8000/openapi.json
- 健康检查： http://localhost:8000/health
- SQLite 数据存放在命名卷 `scroll_data`（容器内 `/data/scrolls.db`），重启不丢。
- 首次启动自动播种一条可解的示范长卷（`SEED_DEMO=1`，已有数据时不重复播种）。

## 本地直接运行（不用 Docker）

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
# 可选环境变量：SCROLL_DB（默认 /data/scrolls.db）、SEED_DEMO=1
```

## 核心规则与接口

### 规则

1. 待拍区、固定点、落点均为 1~8 个；落点编码唯一，引用的区/点必须存在。
2. 创建长卷时的初始压条布置必须压住全部固定点，否则 422 拒绝。
3. 一次只能把一根压条从在位落点挪到**空落点**；拿起后剩余压条若不能覆盖
   全部固定点（失压），该挪动 409 退回，现场状态不变。
4. 区在没有任何在位压条遮挡时才算露出；只有露出的区才能登记拍清。
5. 已拍清的区可改判重拍（回到 pending），方案会重新把它纳入待拍目标。

### 并发与一致性

6. 挪动、拍清、改判重拍都在同一写事务（BEGIN IMMEDIATE）内完成
   "读实况 → 校验 → 入账"：两台终端同时登记时被串行化，后入账的一笔
   按前一笔生效后的实况校验——前一笔若让它拿起失压或遮住要拍清的区，
   后者 409 退回，实况与流水都不因退回而改变；两笔先后都合规则都入账。
7. 流水与实况永不脱节：从初始落点（详情接口 `initial_occupied`）顺着
   挪动流水重放，每步合规且终点等于当前在位落点。
8. 取景（`/plan`）与详情读取同一时刻的一致性快照（WAL 读事务），
   快照取出后求解在事务外进行，求解期间现场仍可正常登记。

### 主要接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/scrolls` | 录入长卷（区、固定点、落点、起始位置、初始在位压条） |
| GET | `/api/scrolls` / `/api/scrolls/{id}` | 列表 / 详情（含当前压条与拍清实况） |
| GET | `/api/scrolls/{id}/plan` | 按当前实况重新出最少挪动方案；无解时 `solvable=false` |
| POST | `/api/scrolls/{id}/moves` | 登记一次实际挪动，不合规退回 |
| POST | `/api/scrolls/{id}/shots/clear` | 把当前露出的区登记为拍清 |
| POST | `/api/scrolls/{id}/shots/reset` | 已拍清的区改判重拍 |
| GET | `/api/scrolls/{id}/moves` | 挪动流水 |

方案响应中每一步包含：移位（`bar_from` → `to_slot`）、移位后在位落点、
当时露出的全部区 `visible_regions` 和相对上一步新露出的区 `newly_visible`。

## 最少挪动的求法

压条彼此不可区分，状态即"在位落点集合"的位掩码（最多 2^8=256 个状态）。
BFS 从当前状态出发，只展开合法挪动（拿起后仍全覆盖固定点、目标落点为空），
首个让所有待拍区同时露出的状态即给出最短序列；按落点编码字典序展开保证
结果确定。已拍清的区不再作为目标，但每步仍会报告全部露出区，便于顺带补拍。

## 测试

```bash
pip install -r requirements.txt pytest httpx
pytest tests/ -q                       # 21 个单元/API/并发测试
# 真实服务演练（先启动 uvicorn，SEED_DEMO=1）：
python tests/http_demo.py
```

测试重点覆盖：初始失压拒绝、BFS 最短性、拿起即失压退回、挪到占用落点退回、
遮挡中登记拍清退回、重复拍清/重复重拍退回、改判重拍后重新规划、无解上报且
实况保留；并发场景覆盖：交错登记同一空落点只入账一笔、前一笔致后一笔失压
409、两笔都合规则都入账且流水可重放、挪动与拍清交错等价于某种先后串行、
重拍风暴中取景自洽、多线程混杂登记后流水重放还原实况。
