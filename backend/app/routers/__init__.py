"""业务路由汇总：跨模块协同路由 + 通用资源路由。

cross_module 必须先注册：通用资源路由的 /api/{module}/{entry_id}
会按段数匹配 /api/cross-module/<固定路径>，先注册资源路由会把
跨模块固定路径误当 entry_id 解析而 422。
"""
from __future__ import annotations

from app.routers import resource, cross_module

ROUTERS = [cross_module, resource]