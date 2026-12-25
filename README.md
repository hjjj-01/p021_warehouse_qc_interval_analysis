# 三仓服装质检作业间隔分析
好春仓次日复盘。独立 FastAPI 应用提供 Vue 3 网页，所有访客可浏览并在「标准维护」保存新版本。北京时间为业务时间。

当前应用版本：`1.2.6`。版本记录见 [版本记录](版本记录.md)，发布说明见 [RELEASE_NOTES.md](RELEASE_NOTES.md)。运行中的版本可通过 `GET /api/version` 核对。

## 本地运行

在本项目目录执行。已附构建后的网页。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

打开 [本机网页](http://127.0.0.1:18721/)。首次打开时没有业务数据和预设标准。本地默认库是 `runtime/qc.sqlite3`。正式使用可以复制 `.env.example` 为 `.env`，设置独立的 `QC_DATABASE_URL=mysql+pymysql://用户名:已编码密码@主机:3306/库名?charset=utf8mb4`。数据库须已创建，启动时建立本项目的三张表。密码中的特殊字符需 URL 编码。监听地址和端口分别由 `QC_HOST`、`QC_PORT` 指定。单服务进程运行。

## 首次建标与复盘

1. 在「标准维护」填共用中断线（分钟）。逐项录入标准秒数、允许快百分比、允许慢百分比。整项留空表示缺标准。保存立即按北京时间生效，已保存的版本永久保留。
2. 「管理层看板」默认展示当前业务日，可切换日期和仓库。页面展示核心指标、仓库正常率变化趋势、今日异常预警、员工近 30 天表现和异常款号分析。成功空批次显示 0，尚未取得完整批次显示待采集。来源或同步失败且有旧批次时，保留旧记录并显示失败原因。
3. 从员工行进入趋势与明细，查看每日作业日志和逐件扫描记录。管理看板明细以当前正常区间浮动值展示，员工明细页仍可切换作业当时和当前口径，查看同仓同员工同日的前后扫描时间、流水号、SKU 与两套判定。正常率 = 正常 /（正常 + 偏快 + 偏慢）。
4. A 到 B 归 A，扫描日以 A 的北京时间为准。达到中断线优先单列；其余有效间隔与前件标准的上下限比较，两端均含。最后一件单列。若同刻多笔缺少可靠先后，保留这些记录，标记“扫码时间相同”。上一笔到这一组的时间仍可确定，但后一件身份可能无法确定。

## 连接 P020

在 **P020 服务**配置 `DP_QC_FEED_DIR`、`P021_SERVICE_TOKEN`，执行中台 `python -m platform_api.cli init-db`。三个真实上游尚待提供；当前支持从约定目录读取三份有完整性声明的导出。字段及操作见 [P020 接入说明](../P020_Data_Platform/04_交付物/逐件质检采集与发布.md)。

在 **P021 服务**配置 `P020_BASE_URL`（含部署前缀，不带 `/api`）以及与中台相同的 `P021_SERVICE_TOKEN`。该 Token 需要同时拥有中台员工查询接口权限。员工名单接口默认使用 `https://xyx.lspuda.top/data-platform/api/v1/employees`，也可通过 `P020_EMPLOYEES_URL` 单独指定。P021 启动时和每天刷新一次名单，只保留 `warehouse=haochun`、`status=active`、`job=质检员` 的员工编号。服务启动后读取昨日好春仓批次，并自动检查最近 8 个完整作业日中缺失或失败的好春仓批次，再按当天已完成时段增量更新。普达仓和雅艺仓不再同步或展示。所有页面查询只访问 P021 本地库。

SKU 基础数据通过 P020 `/api/v1/product-skus` 每天北京时间 03:25 同步一次，请求分页大小为 1000。标准维护页面顶部可手动触发同步。季节和全检／半检均使用最近一次成功的当前 SKU 快照，成功同步后会重新计算全部历史事实、看板聚合、员工表现、预警和款号分析。同步失败时保留旧快照并显示失败状态。看板选择单日时预警取该日，选择范围时预警取范围第一天，预警明细使用完整时间筛选范围。

名单中的 `employee_no` 和 `haochun_id` 都作为好春仓员工标识，与质检流水的 `creator` 对照。名单首次请求失败时保留已有本地数据并跳过新的同步，已有成功名单则继续沿用。

P021 过滤掉员工姓名包含“佰新”的质检记录，其他员工记录才会写入本地事实表。历史本地事实启动时按同一口径治理。管理层看板使用本地聚合表，不向浏览器传输百万级逐件明细。当天指标读取当前已完成的增量时段，长期员工、仓库趋势和异常款号只使用完整作业日。预警条件为员工当天可判定件数至少 100 且异常率至少 50%，按仓库、员工、作业日保存，保留 90 天，恢复正常或当天快照中消失后自动标记为已恢复。

```powershell
# P020 项目目录。日期替换为已交付的作业日。
python -m platform_api.cli collect-qc --date 2026-12-01

# P021 项目目录
python run.py sync --date 2026-12-01
```

## 接口与开发

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | /api/context | 北京时间昨日、仓库清单、判定状态、连接配置状态 |
| GET | /api/version | 返回项目名称和当前应用版本 |
| GET / PUT | /api/rules | 读最新标准或提交完整规则版本，base_version 防止并发编辑覆盖 |
| GET | /api/sku-sync | SKU 基础数据同步状态 |
| POST | /api/sku-sync | 手动同步 SKU 基础数据 |
| GET | /api/summary | 按 day、warehouse、可选姓名关键词 search 返回仓库汇总、员工汇总及采集状态 |
| GET | /api/details | 按 day 或 start/end 时间范围、warehouse、employee_name（姓名关键词）、sku、changed、status、basis 分页读取两套逐件判定。时间范围最多 31 个自然日，employee 用于从汇总行精确定位员工 |
| GET | /api/details/export | 按员工明细当前筛选条件导出全部匹配记录为 Excel，不受分页限制 |
| GET | /api/dashboard/summary | 管理层看板核心指标、当天预警、仓库趋势和数据覆盖状态 |
| GET | /api/dashboard/employees | 近 30 个完整作业日员工汇总，支持姓名关键词和仓库筛选 |
| GET | /api/dashboard/employees/{warehouse}/{employee_id}/trend | 员工逐日正常率和线性趋势详情 |
| GET | /api/dashboard/warehouses/trend | 仓库近 30 个完整作业日趋势 |
| GET | /api/dashboard/skus | 异常款号聚合，返回 SKU 中文名称、款型和检验方式 |
| GET | /api/dashboard/skus/details | 指定仓库和 SKU 的全部已入库日期逐件明细，支持分页 |
| GET | /api/dashboard/alerts | 指定作业日的预警记录 |

源码修改后在 `web` 中执行 `npm ci`、`npm run build`。运行 `python -m pytest tests/test_analysis.py tests/test_dashboard.py` 需要 pytest 以及相邻 P020 的 requirements。浏览器交互验收使用 `python tests/browser_check.py`，需要 Playwright Chromium 与已构建前端。测试仅使用临时库和隔离样例。

前端构建产物使用相对资源路径，API 根据 `document.baseURI` 生成。相同构建产物可从 `/` 或 nginx 代理的 `/qc-interval/` 打开，入口末尾斜杠由 nginx 统一补齐。

