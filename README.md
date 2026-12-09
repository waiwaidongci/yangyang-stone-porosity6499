# 石材切片开放孔隙率外推

蒙川石材工程实验站样片组的纯后端工作流。冷冻前按干密度、回波、吸液速率和细纹宽度推测孔隙率。缓砂片偏线性，开裂片在高吸液区出现非线性，单一模型在两端误差大。向饱水复验岗交接孔隙率估计、两基模型分歧和需要重做吸液试验的样片。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            石材切片开放孔隙率外推的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现折外堆叠回归
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询和结果审核接口
│   │   ├── schemas/           校验数据集和计算任务的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18262/healthz
curl --fail http://127.0.0.1:18262/api/workflow
```

直接访问 API 使用端口 19262，通过网关使用 18262，PostgreSQL 映射至 17762。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `limestone-coupon-a23.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-stone-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/stone-coupon-probes` 定位 `limestone-coupon-a23.csv`。自有批次通过 `POST /api/stone-coupon-probes` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/stone-coupon-probes/csv?name=<文件名>` 上传，请求类型为 `text/csv`。外协混批的小数/百分数孔隙率、中文表头与 `station`（站别）、`caliber`（口径）列可直接上传，归一与保留规则见下文“外协混批的记录口径归一”。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 折外堆叠回归 指标 `holdout_mae`。门槛为 ≤ 3.5，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18262/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-stone-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 下游接口

批准后可从 `GET /api/runs/{id}/release/work-plan` 获取分流后的交班计划。下游可按 `mode=all|routine|review|pending` 筛选（`pending` 为口径不明、等下一班补口径的片），并以 `limit` 和 `offset` 分页。每次分页都返回发布批次 SHA-256；每个交班条目含 `id`、`station`（站别）、`porosity_raw`（原始数值）、`caliber_status`、`lane`、`disposition` 与主估计 `estimated_porosity_pct`。`GET /api/runs/{id}/triage` 支持可选 `lane=repeat_capillary|priority_saturation` 过滤，其 `total`/条目与报告 `handoff.review_ids` 完全一致。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `dry_density` | 1–3.8 |
| `echo_speed` | 500–7500 |
| `capillary_rate` | 0–12 |
| `fissure_mm` | 0–2 |
| `porosity_pct` | 0–55（归一后一律为百分数） |

调优字段为 `meta_alpha`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

### 外协混批的记录口径归一

外协批次的孔隙率可能写成小数比例（`0.183`）、百分数（`18.3`）或带百分号的文本（`"18.3%"`），CSV 表头还可能是中文（`片号/站别/孔隙率/口径`）。导入时由 `backend/src/domain/porosity.py` 按片号逐行归一到百分数：

- 带 `%`/`percent` 或显式单位标记的按声明换算；裸数值大于 1 视为百分数，`[0,1]` 的小数按比例 ×100；整批全为小数量级时按“小数批”统一换算。
- 原始孔隙率单元格保留在 `porosity_raw`，送样单站别保留在 `station`，原口径措辞保留在 `caliber_raw`，均随片号进入数据集、作业报告、`release.csv` 与交班计划，饱水岗可按片号+站别对上实物。
- 口径明确为“不明/unknown/待补”或无法安全判定的片，标记 `caliber_status=ambiguous` 并进入独立的 `caliber_pending`（口径待补）车道，只给特征估计作参考，**不进入**复核名单或高孔隙复验，等下一班补口径后重跑。
- 计算按片号排序后做确定性切分与折外估计，输入乱序不改变任一片的车道与结论；报告为批次内每一片都生成记录（不再只有 holdout 切片），复核名单、`/triage`、`/release/work-plan` 与 `release.csv` 同源同序、计数一致。
- `POST /api/runs` 的可选参数 `priority_slots` 给出当天高孔隙复验位数量：真正的 `priority_saturation` 片仍全部留在复核名单中，只按估计值降序标注 `recheck_slot=today/next_shift`。
- 180 片批次的归一、拟合与交班汇总在本机约 0.1 秒量级（含 sklearn 导入约 0.5 秒），满足交班耗时不超过 5 秒。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
