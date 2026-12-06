"""Управление разрешениями браузера: выдача и запрет до запроса сайта."""

from __future__ import annotations

from .api import (
    apply_permissions,
    async_apply_permissions,
    build_permission_commands,
    build_permission_prefs,
)
from .models import Permission, PermissionPolicy, PermissionSetting

__all__ = [
    "Permission",
    "PermissionPolicy",
    "PermissionSetting",
    "apply_permissions",
    "async_apply_permissions",
    "build_permission_commands",
    "build_permission_prefs",
]
