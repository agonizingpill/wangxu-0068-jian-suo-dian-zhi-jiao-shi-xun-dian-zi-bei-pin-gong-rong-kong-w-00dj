# 检索点 · 职教实训电子备品共容孔位估计

梧台职教电子实训室有两名指导老师与一名库管。旧台账 `实验导轨备品移交流.xlsx` 仅按“通用件”标记模块。新旧导轨看似孔距一致，多个偏差联动却无法靠单列过滤；实测负载和实际装孔回执时常没有附入移交。检索点维护导轨、零件几何、实际装载和单一物理备品的交割轨迹。示例为模拟指导老师实训记录。

## 启动和权限

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl -fsS http://localhost:18647/health
```

Nginx 18647、FastAPI 19647、PostgreSQL 18147，加 Python worker、Redis 五服务。OpenAPI 居 `/openapi.json`，业务模块在 `backend/domain/`，表约束在 `backend/migrations/`。本机可装依赖配置 `PROJECT_ID`、`DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`，运行 `uvicorn main:app` 和 `python -m core.queue_worker`。seed 提供新旧导轨、四块用例库存和 50 个合格孔位残差。MIT License。

通过 `/auth/login` 取 JWT Bearer。主管 `admin / admin-wangxu-demo` 建资产和签交割，实训员 `operator / operator-wangxu-demo` 排候选和录现场陪检，观察员 `viewer / viewer-wangxu-demo` 核对估算与移交。

## 实训练习

1. 08:30 查看 `RAIL-RED` 的新型导轨所需几何和 8 单位负载。
2. 08:45 worker 用 50 个合格残差拟合三维协方差，给实物库存排序。
3. 09:00 挑孔位合适但序代为旧型的 `MOD-OLD`，创建拟装申请。
4. 09:15 尝试交割，申请因缺实体试装及陪检证据被阻止。
5. 09:30 登记实物序列、陪检负载和适配片回执。缺适配或实测超限时退回。
6. 09:45 主管核对独立操作者与签发事件，冻结备品出库。
7. 10:00 候选更新后已交割序列不再可领。

比较三维孔距、偏置和深度残差，用样本协方差加对角正则化求 Mahalanobis 平方距离，硬约束为距离不超 12 且负载充足。结果附协方差、中心、候选残差和训练摘要。新旧 `classic` 和 `revised` 在 `assets.py` 和库存迁移定义。混代要求实体试装、适配片编号。所有交割需独立实际陪检与负载落在可接受区间。

## 课前备料划线

库管开课时用往期拟装单冻结一份划线计划（`POST /prep-plans`，`domain/prep_planning.py`）：

- 距离取开单时引用的 `rail_estimates` 快照里该候选的 `distance_sq`，新旧导轨（`classic`/`revised`）各定一个上限；线只落在实际出现过的距离上，同代同分整组入围、不拆单。
- 入围单中「试装失败 + 没回音」去重拟装单数不超过两单（`eligible_budget`，成功不受限）。
- 先最大化总入围数，再最大化两代中较低的入围率；帕累托占优的线对优先，剩余平局按确定性保守次序兜底，结果与全部候选线对一并写入计划快照。
- 实训员按次登记试装（`POST /intakes/{code}/trial-attempts`），重试是独立行但统计按 distinct 拟装单，失败后重试成功只算一单成功。
- 计划只统计 `frozen_at` 之前的尝试；晚到的试装记录不进本堂课，留下次冻结时计入。

本机无数据库时可跑纯算法与编排测试：`cd backend && python -m pytest tests/`。
