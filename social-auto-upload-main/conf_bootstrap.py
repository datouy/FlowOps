# -*- coding: utf-8 -*-
"""启动期兜底：全新克隆里没有 conf.py 时，用 conf.example.py 生成一份。

``conf.py`` 被 ``.gitignore`` 忽略（每人本地配置：Chrome 路径、代理等），但 Web 后端、
发布执行器、CLI 在**导入期**就 ``from conf import BASE_DIR``。别人把仓库拉下来直接
``python sau_backend.py`` 会因为缺这个文件报 ModuleNotFoundError。

用法：入口模块在 import conf 之前先 ``import conf_bootstrap``，其余模块不用管。
"""
from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
CONF_FILE = BASE_DIR / "conf.py"
CONF_EXAMPLE = BASE_DIR / "conf.example.py"


def ensure_conf() -> Path | None:
    """缺 conf.py 时按 conf.example.py 生成，返回最终路径（示例也缺则返回 None）。"""
    if CONF_FILE.is_file():
        return CONF_FILE
    if not CONF_EXAMPLE.is_file():
        return None
    CONF_FILE.write_text(CONF_EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    return CONF_FILE


CONF_PATH = ensure_conf()
