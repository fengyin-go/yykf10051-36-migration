"""业务路由汇总：通用资源路由按模块 key 分派到独立业务服务。

车辙单位迁移路由自带 ``/api/rut-migration`` 固定前缀，必须排在通用资源路由之前，
否则 ``/api/rut-migration/state`` 会被 ``/api/{module}/{entry_id}``（entry_id 为 int）
抢先匹配成 422。
"""
from app.routers import rut_migration, resource

ROUTERS = [rut_migration, resource]
