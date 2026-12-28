# -*- coding: utf-8 -*-
"""《我爱背单词》控制台前端入口。

启动顺序：先运行后端服务（默认 http://127.0.0.1:8000），再执行：
    python frontend/main.py
可通过环境变量 API_BASE_URL 覆盖后端地址。
"""

import os
import sys

# 兼容 `python frontend/main.py` 与 `python -m frontend.main` 两种启动方式
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from api_client import APIClient
    from menu import MenuApp
else:
    from .api_client import APIClient
    from .menu import MenuApp


def main() -> None:
    """创建 API 客户端并启动控制台菜单。"""
    MenuApp(APIClient()).run()


if __name__ == "__main__":
    main()
