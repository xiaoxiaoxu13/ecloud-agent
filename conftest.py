"""pytest 公共配置。

放在仓库根目录的作用：把仓库根加入 sys.path，这样 `pytest`（不带 `python -m`）
也能 import app 包 —— 否则只有从根目录用 `python -m pytest` 才跑得动。
"""

import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# starlette 1.7 + httpx 0.28 的弃用提示，与本项目无关，屏蔽掉以免污染测试输出
warnings.filterwarnings("ignore", message="Using `httpx` with `starlette.testclient`")
