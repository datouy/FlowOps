# -*- coding: utf-8 -*-
"""让 ``import session_keeper`` 这类顶层导入在没有安装包的情况下也能跑。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
