"""测试环境准备：避免 import at.server 时在仓库里建出 at.db。"""

from __future__ import annotations

import os

os.environ.setdefault("AT_DB_URL", "sqlite://")
