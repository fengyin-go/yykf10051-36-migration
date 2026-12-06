# 路面检测协作台

检测员协同记录路面裂缝、坑槽和车辙检测数据，分段评定路况等级并核对养护建议。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 路段划分 | `segment` | 路段 | 路段编号、起点桩号、终点桩号 |
| 裂缝记录 | `crack` | 裂缝 | 裂缝编号、裂缝类型、裂缝长度 |
| 坑槽标记 | `pothole` | 坑槽 | 坑槽编号、坑槽面积、坑槽深度 |
| 车辙测量 | `rut` | 车辙 | 车辙编号、车辙深度、车辙宽度 |
| 路况评级 | `grade` | 路况评级 | 评级编号、路段编号、评定等级 |
| 养护方案 | `repair` | 养护方案 | 方案编号、病害类型、处置措施 |
| 纹理检测 | `texture` | 纹理 | 纹理编号、构造深度、摩擦系数 |
| 弯沉检测 | `deflection` | 弯沉 | 弯沉编号、弯沉数值、加载轴重 |
| 芯样采集 | `core` | 芯样 | 芯样编号、采集位置、芯样直径 |
| 标线评估 | `marking` | 标线 | 标线编号、标线类型、逆反射值 |
| 排水设施 | `drainage` | 排水设施 | 设施编号、设施类型、堵塞程度 |
| 材料取样 | `material` | 材料取样 | 取样编号、材料类型、取样日期 |
| 接缝检查 | `joint` | 接缝 | 接缝编号、接缝类型、嵌缝料状态 |
| 日常巡查 | `patrol` | 巡查 | 巡查编号、巡查路线、巡查日期 |
| 抗滑检测 | `skid` | 抗滑检测 | 检测编号、摆式摩擦值、检测速度 |
| 平整度测量 | `roughness` | 平整度 | 测量编号、IRI值、测量长度 |
| 桥面检测 | `bridge` | 桥面 | 桥面编号、桥面铺装、伸缩缝状态 |
| 气候记录 | `climate` | 气候 | 记录日期、气温读数、降水量值 |
| 完工验收 | `accept` | 完工验收 | 验收编号、养护方案、验收日期 |
| 费用台账 | `budget` | 费用台账 | 台账编号、费用类别、发生金额 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 车辙读数单位迁移（RUT-UNIT-MM-V1）

针对“旧数据库车辙深度/宽度单位混用”的专项迁移：把有明确单位的读数折算成可比较的毫米值并签发
**车辙单位换算凭据**；无单位旧读数保留录入原文、标记**未核定**，不能按任意默认单位参加新决策。
新格式独立成表上线，旧 `rut` / `repair` 模块原文一行不改，旧版部署可直接回滚，支持存量混用。

### 换算规则（`backend/app/services/rut_units.py`）

- `1.5 cm` 与 `15 mm` 必须得到同一个毫米值 `15`（Decimal 精确计算，`cm × 10`、`mm × 1`，另兼容 `m` 与中文单位）。
- 仅写 `15`：`status=unverified`、`mm_value=null`、`raw` 原样保留；引用它立项的新养护方案返回 `422 READING_NOT_ELIGIBLE`。
- 无法识别的历史占位文本：`status=invalid`，同样不产生毫米值。
- 凭据含规则版本、原文、数值、单位、因子、毫米值与 SHA-256 完整性哈希；`GET /credentials/{id}` 实时复验（篡改即失效）。

### 基准场景（首次启动幂等写入旧库，`app/services/rut_migration.py`）

同一路段 `SG-RUT-01`（K12+200~K12+400）：

| 原编号（车辙编号） | 深度原文 | 宽度原文 | 迁移结论 |
| --- | --- | --- | --- |
| `RUT-SC-CM-01` | `1.5 cm` | `12 cm` | 深度/宽度均换算为 `15` / `120` mm，凭据有效 |
| `RUT-SC-MM-01` | `15 mm` | `120 mm` | 深度/宽度均为 `15` / `120` mm，与 cm 笔同值 |
| `RUT-SC-NA-01` | `15` | `120 mm` | 深度**未核定**、无毫米值、原文 `15` 留存 |
| `RUT-SC-NEW-22`（切换窗口新确认，验收时登记） | `22 mm` | `180 mm` | `22` mm，凭据有效 |

切换前已确认的两笔历史养护方案（旧 `repair` 行内追加留痕字段，旧版代码会原样透传）：

- `REPA-HIST-15`：引用 `RUT-SC-NA-01`，`采用原写法 = "15"`；
- `REPA-HIST-CM`：引用 `RUT-SC-CM-01`，`采用原写法 = "1.5 cm"`。

### 存储与回滚

- 旧入口不变：`/api/rut`、`/api/repair` 仍读写通用 `modules` 表中的 JSON 行，字段始终是录入原文；
  迁移只读取旧数据，绝不回写旧字段。
- 新存储为同一 SQLite 库内的追加表：`rut_new_records`（毫米值+原文+状态+凭据号）、
  `rut_credentials`（凭据与哈希）、`rut_migration_receipts`（回执，幂等键唯一）、
  `rut_repair_links`（方案-凭据链接快照）、`rut_migration_state`（模式）、
  `rut_migration_runs`（批次/断点）、`rut_migration_events`（审计）。
- 模式三态：`legacy`（旧入口为准/回滚位）、`mixed`（混用，增量追平）、`new`（新存储为主入口）。
  切换只改状态行并写审计事件，不删任何数据；中断后重启进程，回执与凭据按原编号仍可找回。
- 幂等：旧记录以 `legacy-rut:<整数id>`、新登记以 `new-rut:<车辙编号>` 为幂等键；
  重复迁移 / 批次续跑只复用原回执，`migrated=0, skipped=N`，回执按 `source_no`（原编号）唯一可查。

### HTTP 接口（前缀 `/api/rut-migration`，先于通用资源路由注册）

| 方法与路径 | 作用 |
| --- | --- |
| `GET /state` | 当前模式、规则版本、台账计数 |
| `GET /scenario` | 基准场景数据与预期映射 |
| `POST /switch` | `{mode: legacy\|mixed\|new, actor, reason}` 上线/回滚切换 |
| `POST /migrate-one` | `{original_no}` 按车辙编号或旧 id 迁移单笔，返回回执+记录+凭据 |
| `POST /migrate` | `{original_nos?, stop_after?}` 批量/续跑，返回 `counts` 与 `run_id` |
| `GET /receipts/lookup?original_no=` | **按原编号找回成功回执**（回执编号/车辙编号/旧 id 均可） |
| `GET /receipts?original_no=&kind=` | 回执清单（重复迁移核验 `total`） |
| `GET /receipts/{receipt_no}` | 按回执编号查询 |
| `GET /records` / `GET /records/{record_no}` | 新存储毫米记录（原文+mm+核定状态+凭据号） |
| `GET /credentials/{credential_id}` | 读取凭据并实时复验完整性 |
| `POST /readings` | 新入口登记读数（body `{"values": {车辙编号, 车辙深度, 车辙宽度, ...}}`），即时换算+凭据+回执 |
| `POST /repair-plans` | 凭据立项：`{方案编号, references:[{original_no, field?}], 负责人}`；合格引用才落 `repair` 待审清单（状态`待确认`），裸 15 等不合格引用 422 拒单 |
| `POST /repair-plans/{id}/confirm` | 工程师按凭据确认修补条件（复验通过才流转`已确认`） |
| `GET /review-list` | 迁移视角待审清单 + 已换算/未核定读数汇总 |
| `GET /events` | 切换/迁移/确认审计链 |

通用 `POST /api/repair/{id}/actions {"action":"方案确认"}` 也内置同一凭据复验钩子
（`app/services/repair.py`），凭据失效或引用未核定读数时拒绝确认。

前端在左侧导航「车辙单位迁移」（路由 `/rut-migration`，`frontend/src/views/RutMigrationView.vue`）
提供：模式切换、旧记录单笔/批量迁移、回执按原编号找回、新存储毫米表与凭据复验、
22 mm 新记录登记、凭据立项与工程师确认、历史方案原写法回查。

### 验收

```bash
# 后端单元/场景测试（29 项，含 TestClient 全 HTTP 契约；每会话独立临时库）
cd backend && .venv/bin/python -m pytest tests/ -q

# 端到端验收：自管 uvicorn + 独立临时库，中途 SIGKILL 重启复现中断，
# 共 56 个核对点，覆盖题目全部步骤，退出码 0 即通过
cd backend && bash scripts/run_acceptance.sh
```

`scripts/accept_rut_migration.py` 的核对顺序与题目一致：分别迁移 `1.5 cm`/`15 mm` 断言均为 15 mm
并各建方案；裸 `15` 断言未核定、新方案 422、旧接口回查原文；切换 `new` 登记 `RUT-SC-NEW-22`（22 mm）
后强杀服务并同库重启，断言回执按原编号找回且仅一条；切回 `legacy` 核验旧入口与两笔历史方案字段、
批量重跑零新增；再切 `new` 用 22 mm 有效凭据立项并确认，断言方案保留原写法 `22 mm`。
