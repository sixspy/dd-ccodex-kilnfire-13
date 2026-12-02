"""pytest 共享夹具入口（kilnfire-13）。

``client`` 夹具实现在 ``kf_f13_support.py``（三文件共用的临时库卷 TestClient）。
``tests/test_smoke.py`` 自带同名 ``client``，模块内定义优先于本 conftest。
"""
from __future__ import annotations

from kf_f13_support import client  # noqa: F401  # pytest 经模块属性发现夹具
