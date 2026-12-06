"""pytest 全局隔离：每个测试会话使用独立的临时 SQLite 库。

必须在 app.store 被导入之前设置 ``WORKBENCH_DB``；pytest 先加载本 conftest，
再导入测试模块及其 ``app.*`` 依赖。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

if not os.environ.get("WORKBENCH_DB"):
    _tmp_dir = Path(tempfile.mkdtemp(prefix="rut-migration-pytest-"))
    os.environ["WORKBENCH_DB"] = str(_tmp_dir / "workbench.sqlite3")

# 验收场景数据（1.5 cm / 15 mm / 裸 15 / 历史方案）在测试中也保持就绪。
os.environ.setdefault("RUT_SCENARIO_BOOTSTRAP", "1")
