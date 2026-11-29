"""rwmod 功能完整性巡检 (integrity check).

一个独立的、可重复运行的巡检工具，回答三个问题：

1. **功能是否完整** —— 每个功能依赖的 API 路由、面板、CLI 命令是否都还在；
2. **使用逻辑链条是否走得通** —— 用真实模块跑一遍关键链路（排序、写入
   ModsConfig、备份/恢复、队列、标签、多实例……）；
3. **契约是否漂移** —— 后端 OpenAPI、前端类型、前端调用、基线快照之间
   有没有多出/少掉东西。

所有检查都在一个临时 HOME 沙箱里运行（见 ``sandbox.py``），不会读写真实的
``~/.rwmod.*``、LocalLow ``Config/`` 或 ``D:/RimWorld``。

用法::

    .venv\\Scripts\\python.exe -m tools.integrity
    .venv\\Scripts\\python.exe -m tools.integrity --update-baseline
    .venv\\Scripts\\python.exe -m tools.integrity --json report.json
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "1.0"
