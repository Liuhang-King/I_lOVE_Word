# -*- coding: utf-8 -*-
"""《我爱背单词》v1 P0 初版控制台前端入口。

启动顺序：先运行后端服务（默认 http://127.0.0.1:8050），再执行：
    python v1/frontend/main.py
或（在项目根目录）：
    python -m v1.frontend.main
可通过环境变量 API_BASE_URL 覆盖后端地址。
"""

import os
import sys

# 兼容 `python v1/frontend/main.py` 与 `python -m v1.frontend.main` 两种启动方式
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
