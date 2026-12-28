# -*- coding: utf-8 -*-
"""《我爱背单词》控制台菜单交互层（仅使用 Python 标准库）。

依据 docs/01-需求分析.md 第 5 节菜单结构与 docs/00-契约.md 第 3、5 节接口与常量实现。
每个菜单项均为独立函数，可正常返回上级菜单。
"""

from __future__ import annotations

import datetime
import math
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from api_client import (
    APIClient,
    APIError,
    DIFFICULTY_LETTER_MAX,
    DIFFICULTY_DOWN_THRESHOLD,
    DIFFICULTY_UP_THRESHOLD,
    DYNAMIC_DIFFICULTY_WINDOW,
    ERROR_HINTS,
    IMPORT_FORMATS,
    IMPORT_MAX_BYTES,
    MASTERY_STATUS,
    MASTERY_STREAK_THRESHOLD,
    PLAN_DEFAULT_DAYS,
    PLAN_STATUS_LABELS,
    PLAN_STATUSES,
    QUERY_DIRECTION_LABELS,
    QUESTION_OPTION_COUNT,
    QUESTION_TYPES,
    REPORT_GRANULARITIES,
    REPORT_GRANULARITY_LABELS,
    REVIEW_INTERVALS_DAYS,
    SCORE_BY_LEVEL,
    SESSION_TOKEN_TTL_DAYS,
    SOURCE_TYPE_LABELS,
    SOURCE_TYPES,
)

# 内部哨兵：区分“返回上级”“请求失败”与正常的 None 返回值
_BACK = object()
_ERROR = object()
_LINE = "=" * 68
_SUB_LINE = "-" * 68


class _SessionExpired(Exception):
    """内部信号：2001 登录过期，需立即逐级退出子菜单并退回未登录菜单。"""


def _fmt_rate(value: Any) -> str:
    """正确率格式化：0~1 的小数转为百分比。"""
    try:
        rate = float(value or 0)
    except (TypeError, ValueError):
        return "0.0%"
    if 0 < rate <= 1:
        rate *= 100
    return f"{rate:.1f}%"


def _fmt_translations(value: Any) -> str:
    """将 translations 列表或字符串统一为可读文本。"""
    if isinstance(value, (list, tuple)):
        return "；".join(str(item) for item in value if item)
    return str(value or "")


def _fmt_meaning_hint(item: Any) -> str:
    """读取词条上的中文大概表示（形象助记）；缺字段或空值返回空串。"""
    if not isinstance(item, dict):
        return ""
    value = item.get("meaning_hint", "")
    return str(value).strip() if value is not None else ""


def _print_meaning_hint(item: Any, indent: str = "   ") -> None:
    """有中文大概表示时单独打印一行，空值不产生多余空行。"""
    hint = _fmt_meaning_hint(item)
    if hint:
        print(f"{indent}大概表示：{hint}")


def _fmt_date(value: Any) -> str:
    return str(value) if value else "—"


def _fmt_mastery(value: Any) -> str:
    try:
        return MASTERY_STATUS.get(int(value), str(value))
    except (TypeError, ValueError):
        return "—"


def _fmt_level(value: Any) -> str:
    """显示难度等级及对应答对分值。"""
    try:
        level = int(value)
    except (TypeError, ValueError):
        return "—"
    return f"Lv.{level}（{SCORE_BY_LEVEL.get(level, '?')}分）"


class MenuApp:
    """控制台菜单应用，持有 APIClient 并驱动各级子菜单。"""

    def __init__(self, client: Optional[APIClient] = None) -> None:
        self.client = client or APIClient()
        self.last_session_id: Optional[int] = None

    # ------------------------------------------------------------------
    # 通用显示与输入工具
    # ------------------------------------------------------------------
    def _title(self, text: str) -> None:
        print("\n" + _LINE)
        print(f"  {text}")
        print(_LINE)

    def _invoke(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """统一捕获 APIError，打印中文错误与边界提示并返回 _ERROR 哨兵；2001 退回未登录态。"""
        try:
            return func(*args, **kwargs)
        except APIError as exc:
            print(f"\n[错误 {exc.code}] {exc.message}")
            hint = ERROR_HINTS.get(exc.code)
            if hint:
                print(f"  {hint}")
            if exc.code == 2001:
                self.client.logout_local()
                raise _SessionExpired from exc
            return _ERROR

    def _submenu(
        self,
        title: str,
        items: Sequence[Tuple[str, str]],
        handlers: Dict[str, Callable[[], None]],
    ) -> None:
        """通用子菜单循环；按键 '0' 返回上级。"""
        while True:
            self._title(title)
            for key, label in items:
                print(f"  {key}. {label}")
            print("  0. 返回上级")
            choice = input("\n请选择功能编号：").strip()
            if choice == "0":
                return
            if choice in handlers:
                handlers[choice]()
            else:
                print("无效选择，请重新输入（输入 0 返回上级）。")

    def _ask_text(self, prompt: str, allow_empty: bool = False) -> Any:
        while True:
            raw = input(prompt).strip()
            if raw.lower() in ("b", "back", "返回"):
                return _BACK
            if not raw and allow_empty:
                return ""
            if not raw:
                print("输入不能为空，请重新输入（输入 b 返回上级）。")
                continue
            return raw

    def _ask_int(
        self,
        prompt: str,
        low: Optional[int] = None,
        high: Optional[int] = None,
        default: Optional[int] = None,
    ) -> Any:
        while True:
            raw = input(prompt).strip()
            if raw.lower() in ("b", "back", "返回"):
                return _BACK
            if not raw and default is not None:
                return default
            try:
                value = int(raw)
            except ValueError:
                print("请输入整数（输入 b 返回上级）。")
                continue
            if low is not None and value < low:
                print(f"数值不能小于 {low}。")
                continue
            if high is not None and value > high:
                print(f"数值不能大于 {high}。")
                continue
            return value

    def _ask_optional_int(
        self,
        prompt: str,
        low: Optional[int] = None,
        high: Optional[int] = None,
    ) -> Any:
        """回车返回 None（表示不筛选），输入 b 返回上级哨兵。"""
        while True:
            raw = input(prompt).strip()
            if raw.lower() in ("b", "back", "返回"):
                return _BACK
            if not raw:
                return None
            try:
                value = int(raw)
            except ValueError:
                print("请输入整数或直接回车（输入 b 返回上级）。")
                continue
            if low is not None and value < low:
                print(f"数值不能小于 {low}。")
                continue
            if high is not None and value > high:
                print(f"数值不能大于 {high}。")
                continue
            return value

    def _ask_date(self, prompt: str, allow_empty: bool = False) -> Any:
        """输入日期 YYYY-MM-DD；回车可返回今天或 None。"""
        today = datetime.date.today().isoformat()
        while True:
            raw = input(prompt).strip()
            if raw.lower() in ("b", "back", "返回"):
                return _BACK
            if not raw:
                if allow_empty:
                    return None
                return today
            try:
                return datetime.date.fromisoformat(raw).isoformat()
            except ValueError:
                print("日期格式应为 YYYY-MM-DD，例如 2026-12-28（输入 b 返回上级）。")

    def _ask_confirm(self, prompt: str) -> bool:
        return input(prompt).strip().lower() in ("y", "yes", "是")

    def _print_wordbooks(self, books: Sequence[Dict[str, Any]]) -> None:
        if not books:
            print("暂无词本显示，请先新建个人词本。")
            return
        print(f"{'ID':>4}  {'类型':<6}  {'词数':>6}  {'名称':<20}  说明 / 来源")
        print(_SUB_LINE)
        for book in books:
            kind = "公共" if book.get("is_system") else "个人"
            count = book.get("word_count", 0)
            desc = book.get("description") or ""
            source = book.get("source_file") or ""
            extra = " | ".join(x for x in (desc, source) if x)
            print(f"{book.get('id', '-'):>4}  {kind:<6}  {count:>6}  {book.get('name', ''):<20}  {extra}")

    def _all_wordbooks(self) -> Any:
        """获取词本列表并打印，失败返回 _ERROR。"""
        books = self._invoke(self.client.list_wordbooks)
        if books is _ERROR:
            return _ERROR
        if isinstance(books, dict):
            books = books.get("items", [])
        if not isinstance(books, list):
            print("词本列表返回格式异常。")
            return _ERROR
        self._print_wordbooks(books)
        return books

    def _choose_wordbook(
        self,
        allow_all: bool = False,
        writable_only: bool = False,
    ) -> Any:
        """选择词本并返回其 ID；allow_all 时输入 0 返回 None；取消返回 _BACK。"""
        books = self._all_wordbooks()
        if books is _ERROR:
            return _ERROR
        candidates = [book for book in books if not (writable_only and book.get("is_system"))]
        if writable_only and not candidates:
            print("公共词本只读，请先新建个人词本（菜单“7. 词本管理”→“2. 新建个人词本”）。")
            return _BACK
        hint = "输入词本 ID（0 表示全部词本）" if allow_all else "输入词本 ID"
        while True:
            value = self._ask_int(f"{hint}，输入 b 返回上级：", low=0 if allow_all else 1)
            if value is _BACK:
                return _BACK
            if allow_all and value == 0:
                return None
            match = next((book for book in candidates if book.get("id") == value), None)
            if match is None:
                if writable_only and any(
                    book.get("is_system") and book.get("id") == value for book in books
                ):
                    print("公共词本只读，请先新建个人词本，或从上方列表中选择个人词本 ID。")
                    continue
                scope = "个人词本" if writable_only else "词本"
                print(f"未找到该{scope}，请从上方列表中选择 ID。")
                continue
            print(f"已选择词本：{match.get('name')}（ID={value}）")
            return value

    def _show_paginated(
        self,
        fetch: Callable[[int], Any],
        render: Callable[[Dict[str, Any], int], None],
        empty_text: str = "暂无匹配的记录。",
    ) -> None:
        """分页浏览公共逻辑，支持输入页码、n 下一页、p 上一页。"""
        page = 1
        while True:
            data = self._invoke(fetch, page)
            if data is _ERROR or not isinstance(data, dict):
                return
            items = data.get("items") or []
            total = int(data.get("total", len(items)))
            page_size = max(1, int(data.get("page_size", 20)))
            total_pages = max(1, math.ceil(total / page_size))
            print(f"共 {total} 条，当前第 {page}/{total_pages} 页")
            print(_SUB_LINE)
            if not items:
                print(empty_text)
                return
            start_no = (page - 1) * page_size + 1
            for offset, item in enumerate(items):
                render(item, start_no + offset)
            if total_pages <= 1:
                return
            raw = input(f"输入页码 1~{total_pages}（n 下一页 / p 上一页 / 回车返回）：").strip().lower()
            if not raw:
                return
            if raw == "n":
                page = min(total_pages, page + 1)
            elif raw == "p":
                page = max(1, page - 1)
            else:
                try:
                    page = int(raw)
                except ValueError:
                    print("请输入页码、n、p 或直接回车。")
                    continue
                if page < 1 or page > total_pages:
                    print(f"页码超出范围（1~{total_pages}）。")
                    page = min(max(1, page), total_pages)

    def _print_word_item(self, item: Dict[str, Any], no: Optional[int] = None) -> None:
        prefix = f"{no}. " if no is not None else ""
        level = _fmt_level(item.get("difficulty_level"))
        mastery = _fmt_mastery(item.get("mastery_status"))
        streak = item.get("streak_correct", 0)
        next_date = _fmt_date(item.get("next_review_date"))
        print(
            f"{prefix}{item.get('word', '')}  |  {_fmt_translations(item.get('translations'))}"
        )
        _print_meaning_hint(item, "   ")
        detail = []
        if item.get("part_of_speech"):
            detail.append(f"词性：{item['part_of_speech']}")
        if item.get("phonetic"):
            detail.append(f"音标：{item['phonetic']}")
        if detail:
            print("   " + "  ".join(detail))
        if item.get("example"):
            print(f"   例句：{item['example']}")
        print(f"   难度：{level}   掌握状态：{mastery}   连续正确：{streak}   下次复习：{next_date}")

    def _print_summary(self, data: Dict[str, Any]) -> None:
        print(f"  总答题数：{data.get('total_questions', 0)}")
        print(f"  正确题数：{data.get('correct_count', 0)}")
        print(f"  正确率  ：{_fmt_rate(data.get('accuracy_rate'))}")
        print(f"  总得分  ：{data.get('total_score', 0)}")
        print(f"  学习时长：{data.get('study_minutes', 0)} 分钟")
        print(f"  涉及单词：{data.get('unique_words', 0)}")
        print(f"  已掌握词：{data.get('mastered_count', 0)}")
        print(f"  进度词条：{data.get('progress_word_count', 0)}")

    def _print_session_report(self, data: Dict[str, Any]) -> None:
        self._title("本次学习报告")
        minutes = float(data.get("duration_ms", 0) or 0) / 60000
        print(f"  会话 ID  ：{data.get('session_id', self.last_session_id)}")
        print(f"  答题总数 ：{data.get('total_questions', 0)}")
        print(f"  正确题数 ：{data.get('correct_count', 0)}")
        print(f"  正确率   ：{_fmt_rate(data.get('accuracy_rate'))}")
        print(f"  总得分   ：{data.get('total_score', 0)}")
        print(f"  学习耗时 ：{minutes:.1f} 分钟（{data.get('duration_ms', 0)} 毫秒）")
        print(f"  开始时间 ：{_fmt_date(data.get('started_at'))}")
        print(f"  结束时间 ：{_fmt_date(data.get('ended_at'))}")

    def _print_plan(self, plan: Dict[str, Any]) -> None:
        status = PLAN_STATUS_LABELS.get(str(plan.get("status")), str(plan.get("status")))
        name = plan.get("name") or "（未命名）"
        print(
            f"  ID={plan.get('id')} | {name} | 词本 {plan.get('wordbook_id')} | "
            f"总词数 {plan.get('total_words')} | 每日新词 {plan.get('daily_new_count')} | "
            f"{plan.get('start_date')} ~ {plan.get('end_date')}（{plan.get('plan_days')}天）| {status}"
        )

    def _choose_word_id(self) -> Any:
        """输入单词 ID，也支持输入 k 通过关键词查找。"""
        while True:
            raw = input("请输入单词 ID（输入 k 按关键词查找，输入 b 返回上级）：").strip()
            if raw.lower() in ("b", "back", "返回"):
                return _BACK
            if raw.lower() == "k":
                keyword = self._ask_text("请输入要查找的英文或中文关键词：")
                if keyword is _BACK:
                    continue
                data = self._invoke(self.client.query_words, keyword, "auto", None, 1, 20)
                if data is _ERROR:
                    continue
                items = (data or {}).get("items", []) if isinstance(data, dict) else []
                if not items:
                    print("暂无匹配的单词（未找到相关词条），请更换关键词。")
                    continue
                print(f"找到 {len(items)} 条结果：")
                for item in items:
                    print(
                        f"  ID={item.get('word_id')} | {item.get('word')} | "
                        f"{_fmt_translations(item.get('translations'))}"
                    )
                    _print_meaning_hint(item, "     ")
                continue
            try:
                word_id = int(raw)
            except ValueError:
                print("请输入整数单词 ID。")
                continue
            if word_id <= 0:
                print("单词 ID 必须为正整数。")
                continue
            return word_id

    def _choose_plan_id(self) -> Any:
        """展示计划列表并选择计划 ID。"""
        plans = self._invoke(self.client.list_plans)
        if plans is _ERROR:
            return _ERROR
        if not plans:
            print("暂无学习计划，请先新建计划。")
            return _BACK
        print(f"{'ID':>4}  {'词本':>4}  {'状态':<6}  {'每日新词':>8}  {'起止日期':<24}  名称")
        print(_SUB_LINE)
        for plan in plans:
            status = PLAN_STATUS_LABELS.get(str(plan.get("status")), str(plan.get("status")))
            period = f"{plan.get('start_date')} ~ {plan.get('end_date')}"
            print(
                f"{plan.get('id', '-'):>4}  {plan.get('wordbook_id', '-'):>4}  "
                f"{status:<6}  {plan.get('daily_new_count', '-'):>8}  {period:<24}  "
                f"{plan.get('name') or '（未命名）'}"
            )
        return self._ask_int("请输入计划 ID（输入 b 返回上级）：", low=1)

    # ------------------------------------------------------------------
    # 程序入口与顶级菜单
    # ------------------------------------------------------------------
    def run(self) -> None:
        """启动控制台交互循环。"""
        print(_LINE)
        print("  《我爱背单词》控制台版  |  后端地址：" + self.client.base_url)
        print(_LINE)
        try:
            while True:
                try:
                    if self.client.is_logged_in:
                        if not self._logged_in_menu():
                            print("\n感谢使用《我爱背单词》，再见！")
                            return
                    else:
                        if not self._guest_menu():
                            print("\n感谢使用《我爱背单词》，再见！")
                            return
                except _SessionExpired:
                    # 登录过期已在 _invoke 中提示并清除本地令牌，自动退回未登录菜单
                    continue
        except (KeyboardInterrupt, EOFError):
            print("\n\n已结束程序，再见！")

    def _guest_menu(self) -> bool:
        """未登录菜单；返回 False 表示结束程序。"""
        self._title("《我爱背单词》欢迎菜单（未登录）")
        print("  1. 注册新用户")
        print("  2. 登录")
        print("  0. 退出程序")
        choice = input("\n请选择功能编号：").strip()
        if choice == "1":
            self._handle_register()
        elif choice == "2":
            self._handle_login()
        elif choice == "0":
            return False
        else:
            print("无效选择，请重新输入。")
        return True

    def _logged_in_menu(self) -> bool:
        """登录后的主菜单；返回 False 表示结束整个程序。"""
        user = self.client.user or {}
        name = user.get("nickname") or user.get("username") or "用户"
        self._title(f"《我爱背单词》主菜单　|　当前用户：{name}")
        print("  1. 词典导入")
        print("  2. 单词查询")
        print("  3. 背单词")
        print("  4. 查询学习效果")
        print("  5. 进度与难度设置")
        print("  6. 复习功能")
        print("  7. 词本管理")
        print("  8. 每日计划")
        print("  9. 查看当前用户")
        print("  0. 退出登录 / 结束程序")
        choice = input("\n请选择功能编号：").strip()
        handlers = {
            "1": self._menu_import,
            "2": self._menu_query,
            "3": self._menu_study,
            "4": self._menu_reports,
            "5": self._menu_progress,
            "6": self._menu_review,
            "7": self._menu_wordbooks,
            "8": self._menu_plans,
            "9": self._handle_me,
            "0": self._handle_logout,
        }
        if choice in handlers:
            if choice == "0":
                return self._handle_logout()
            handlers[choice]()
        else:
            print("无效选择，请重新输入。")
        return True

    # ------------------------------------------------------------------
    # 认证相关
    # ------------------------------------------------------------------
    def _handle_register(self) -> None:
        self._title("注册新用户")
        username = self._ask_text("请输入用户名（输入 b 返回）：")
        if username is _BACK:
            return
        print("密码输入不会回显。")
        import getpass

        password = getpass.getpass("请输入密码：").strip()
        if not password:
            print("密码不能为空，注册取消。")
            return
        nickname = self._ask_text("请输入昵称（可留空，输入 b 返回）：", allow_empty=True)
        if nickname is _BACK:
            return
        data = self._invoke(self.client.register, username, password, nickname or None)
        if data is _ERROR:
            return
        print(f"\n注册成功！用户 ID={data.get('user_id')}，用户名={data.get('username')}")
        print("请登录后再使用各项功能。")

    def _handle_login(self) -> None:
        self._title("用户登录")
        username = self._ask_text("请输入用户名（输入 b 返回）：")
        if username is _BACK:
            return
        import getpass

        password = getpass.getpass("请输入密码：").strip()
        if not password:
            print("密码不能为空，登录取消。")
            return
        data = self._invoke(self.client.login, username, password)
        if data is _ERROR:
            return
        user = data.get("user") or {}
        print(
            f"\n登录成功！欢迎，{user.get('nickname') or user.get('username') or username}"
            f"（会话有效期 {SESSION_TOKEN_TTL_DAYS} 天）"
        )

    def _handle_logout(self) -> bool:
        """退出登录；返回 True 表示同时结束程序。"""
        self._title("退出登录")
        if self._invoke(self.client.logout) is not _ERROR:
            print("已退出登录，本地令牌已清除。")
        else:
            self.client.logout_local()
        return self._ask_confirm("是否直接结束程序？[y/N]：")

    def _handle_me(self) -> None:
        self._title("当前用户信息")
        data = self._invoke(self.client.get_me)
        if data is _ERROR:
            return
        print(f"  用户 ID  ：{data.get('user_id')}")
        print(f"  用户名   ：{data.get('username')}")
        print(f"  昵称     ：{data.get('nickname') or '—'}")
        print(f"  注册时间 ：{_fmt_date(data.get('created_at'))}")
        print(f"  最近登录 ：{_fmt_date(data.get('last_login_at'))}")

    # ------------------------------------------------------------------
    # 1. 词典导入
    # ------------------------------------------------------------------
    def _menu_import(self) -> None:
        self._submenu(
            "1. 词典导入",
            [
                ("1", "选择词本并导入 TXT / CSV 文件"),
                ("2", "查看导入记录"),
            ],
            {"1": self._handle_import_file, "2": self._handle_import_logs},
        )

    def _handle_import_file(self) -> None:
        self._title("1.1 导入词典文件")
        book_id = self._choose_wordbook(writable_only=True)
        if book_id in (_BACK, _ERROR):
            return
        path = self._ask_text("请输入本地词典文件路径（.txt / .csv，输入 b 返回）：")
        if path is _BACK:
            return
        path = path.strip('"').strip("'")
        print(
            f"支持格式：{', '.join('.' + fmt for fmt in IMPORT_FORMATS)}，"
            f"单文件不超过 {IMPORT_MAX_BYTES / 1024 / 1024:.0f}MB；正在上传，请稍候..."
        )
        data = self._invoke(self.client.import_words, book_id, path)
        if data is _ERROR:
            return
        print("\n导入完成：")
        print(f"  日志 ID  ：{data.get('log_id')}")
        print(f"  文件名   ：{data.get('file_name')}（{data.get('file_format')}）")
        print(f"  总行数   ：{data.get('total_rows')}")
        print(f"  成功行数 ：{data.get('success_rows')}")
        print(f"  失败行数 ：{data.get('failed_rows')}")
        print(f"  导入状态 ：{data.get('status')}")
        if data.get("error_detail"):
            print(f"  错误摘要 ：{data['error_detail']}")

    def _handle_import_logs(self) -> None:
        self._title("1.2 导入日志查询")
        book_id = self._ask_optional_int("按词本筛选？输入词本 ID，回车查看全部（b 返回）：", low=1)
        if book_id is _BACK:
            return
        self._show_paginated(
            lambda page: self.client.get_import_logs(wordbook_id=book_id, page=page),
            self._render_import_log,
            empty_text="暂无导入记录，导入词典文件后即可查看。",
        )

    @staticmethod
    def _render_import_log(item: Dict[str, Any], no: int) -> None:
        detail = item.get("error_detail") or ""
        print(
            f"{no}. 日志 {item.get('id')} | 词本 {item.get('wordbook_id', '—')} | "
            f"{item.get('file_name')}（{item.get('file_format')}）| "
            f"总计 {item.get('total_rows')} / 成功 {item.get('success_rows')} / "
            f"失败 {item.get('failed_rows')} | {item.get('status')} | {item.get('imported_at')}"
        )
        if detail:
            print(f"    错误摘要：{detail}")

    # ------------------------------------------------------------------
    # 2. 单词查询
    # ------------------------------------------------------------------
    def _menu_query(self) -> None:
        self._submenu(
            "2. 单词查询",
            [
                ("1", "英文查中文（en2zh）"),
                ("2", "中文查英文（zh2en）"),
                ("3", "双向自动识别（auto）"),
            ],
            {
                "1": lambda: self._handle_query("en2zh"),
                "2": lambda: self._handle_query("zh2en"),
                "3": lambda: self._handle_query("auto"),
            },
        )

    def _handle_query(self, direction: str) -> None:
        self._title(f"2. 单词查询　|　{QUERY_DIRECTION_LABELS[direction]}")
        keyword = self._ask_text("请输入查询关键词（输入 b 返回上级）：")
        if keyword is _BACK:
            return
        book_id = self._ask_optional_int("限定词本？输入词本 ID，回车查全部（b 返回）：", low=1)
        if book_id is _BACK:
            return
        first_request = True

        def fetch(page: int) -> Any:
            nonlocal first_request
            data = self.client.query_words(keyword, direction, book_id, page, 20)
            if first_request:
                first_request = False
                if isinstance(data, dict):
                    print(
                        f"方向：{QUERY_DIRECTION_LABELS.get(str(data.get('direction')), direction)}"
                        f" | 关键词：{keyword} | 共 {data.get('total', 0)} 条"
                    )
            return data

        self._show_paginated(
            fetch,
            self._print_word_item,
            empty_text="暂无匹配的单词（未找到相关词条），请更换关键词或调整词本筛选。",
        )

    # ------------------------------------------------------------------
    # 3. 背单词
    # ------------------------------------------------------------------
    def _menu_study(self, fixed_source_type: Optional[str] = None) -> None:
        items = [
            ("1", "选择题型、词本与题量开始背词"),
            ("2", "查看最近一次学习报告"),
            ("3", "题型与计分规则说明"),
        ]
        handlers = {
            "1": lambda: self._handle_study_start(fixed_source_type),
            "2": self._handle_last_report,
            "3": self._handle_study_rules,
        }
        title = "6.3 复习专项练习" if fixed_source_type == "review" else "3. 背单词"
        self._submenu(title, items, handlers)

    def _handle_study_start(self, fixed_source_type: Optional[str] = None) -> None:
        self._title("3.1 开始背单词")
        book_id = self._choose_wordbook()
        if book_id in (_BACK, _ERROR):
            return

        print("\n请选择题型（0 表示混合随机出题）：")
        for key, label in QUESTION_TYPES.items():
            print(f"  {key}. {label}")
        question_type = self._ask_int("请输入题型编号 0~4（默认 0 混合）：", 0, 4, default=0)
        if question_type is _BACK:
            return

        source_type = fixed_source_type
        plan_id = None
        if source_type is None:
            print("\n请选择题目来源：")
            for index, src in enumerate(SOURCE_TYPES, 1):
                print(f"  {index}. {SOURCE_TYPE_LABELS[src]}（{src}）")
            src_choice = self._ask_int("请输入来源编号 1~4（默认 4 练习词）：", 1, 4, default=4)
            if src_choice is _BACK:
                return
            source_type = SOURCE_TYPES[src_choice - 1]
            if source_type == "plan":
                plan_id = self._choose_plan_id()
                if plan_id in (_BACK, _ERROR):
                    return

        count = self._ask_int("请输入本轮题量 1~100（默认 20）：", 1, 100, default=20)
        if count is _BACK:
            return

        mnemonic_mode = self._ask_confirm(
            "是否开启助记模式，在题干与反馈中显示「大概表示」？默认关闭以保证测试效度 [y/N]："
        )

        data = self._invoke(
            self.client.create_study_session,
            book_id,
            question_type,
            plan_id,
            source_type,
            count,
            mnemonic_mode,
        )
        if data is _ERROR or not isinstance(data, dict):
            return
        self.last_session_id = data.get("session_id")
        self._run_study_session(data)

    @staticmethod
    def _normalize_keys(raw: str) -> List[str]:
        """将 'a,c' / 'A，C' / 'A、C' 统一为 ['A', 'C']。"""
        cleaned = raw.upper().replace("，", ",").replace("、", ",").replace(" ", ",")
        keys: List[str] = []
        for part in cleaned.split(","):
            part = part.strip()
            if part and part not in keys:
                keys.append(part)
        return keys

    def _run_study_session(self, session: Dict[str, Any]) -> None:
        """逐题取题、作答、即时反馈，结束后生成单次报告。"""
        sid = session.get("session_id")
        if sid is None:
            print("会话创建失败，未返回 session_id。")
            return
        qtype = session.get("question_type")
        qtype_text = QUESTION_TYPES.get(qtype, "混合题型")
        print(
            f"\n会话已开始：ID={sid}，词本={session.get('wordbook_id')}，"
            f"题型={qtype_text}，助记模式={'开启' if session.get('mnemonic_mode') else '关闭'}，"
            f"开始时间={_fmt_date(session.get('started_at'))}"
        )
        print("答题过程中输入 q 可提前结束并生成本次学习报告。")

        answered = 0
        while True:
            next_data = self._invoke(self.client.get_next_question, sid)
            if next_data is _ERROR or not isinstance(next_data, dict):
                break
            if next_data.get("finished") or not next_data.get("question"):
                print("\n本轮题目已完成，正在生成学习报告...")
                break
            question = next_data["question"]
            options = question.get("options") or []
            valid_keys = {str(opt.get("key", "")).upper() for opt in options}
            option_keys = sorted(valid_keys)
            option_span = f"{option_keys[0]}~{option_keys[-1]}" if option_keys else "A~F"
            option_range = f"{option_span}（共 {len(option_keys)} 个选项）"
            multi = bool(question.get("multi_select"))
            level = question.get("difficulty_level")
            source = SOURCE_TYPE_LABELS.get(str(question.get("source_type")), "")
            actual_qtype = question.get("question_type")
            actual_label = QUESTION_TYPES.get(actual_qtype, qtype_text)
            print("\n" + _SUB_LINE)
            print(
                f"第 {answered + 1} 题 | {actual_label}"
                f" | 难度 {_fmt_level(level)} | 来源 {source or '—'}"
            )
            try:
                requested_qtype = int(qtype)
                degraded_qtype = int(actual_qtype)
            except (TypeError, ValueError):
                requested_qtype, degraded_qtype = 0, 0
            if requested_qtype in (2, 4) and degraded_qtype in (1, 3):
                reason = "同义组不足" if requested_qtype == 2 else "多释义不足"
                print(
                    f"  [题型降级提示] {reason}，已降级为单选题"
                    f"（题型 {degraded_qtype}：{actual_label}）"
                )
                print(
                    f"  实际题型：{actual_label}；本题可选范围：{option_range}"
                    f"（多选题选项范围最多 A~{QUESTION_OPTION_COUNT['multi_max']}）"
                )
            print(f"题干：{question.get('prompt', '')}")
            _print_meaning_hint(question, "")
            for opt in options:
                print(f"  {opt.get('key')}. {opt.get('text')}")

            hint = (
                f"多选：输入选项字母（{option_span}）并用逗号分隔，如 A,C"
                if multi
                else f"单选：从 {option_span} 中选择一个字母"
            )
            start = time.monotonic()
            raw_answer = input(f"{hint}（输入 q 结束）：").strip()
            if raw_answer.lower() == "q":
                print("已提前结束答题，正在生成本次报告...")
                break
            keys = self._normalize_keys(raw_answer)
            if multi:
                valid = bool(keys) and all(k in valid_keys for k in keys)
                if not valid:
                    print(f"输入无效，请选择 {len(valid_keys)} 个选项中的若干个，例如 A,C。")
                    continue
            else:
                if len(keys) != 1 or keys[0] not in valid_keys:
                    print(f"输入无效，请从 {', '.join(sorted(valid_keys))} 中选择一个字母。")
                    continue
            duration_ms = int((time.monotonic() - start) * 1000)

            result = self._invoke(
                self.client.submit_answer,
                sid,
                question.get("word_id"),
                question.get("question_type"),
                keys,
                duration_ms,
            )
            if result is _ERROR or not isinstance(result, dict):
                break
            answered += 1
            correct_keys = result.get("correct_keys") or []
            print("  " + ("✔ 回答正确！" if result.get("is_correct") else "✘ 回答错误。"))
            print(f"  正确答案：{','.join(str(k) for k in correct_keys)}    你的答案：{','.join(keys)}")
            print(f"  本题得分：{result.get('score', 0)}")
            meaning_hint = _fmt_meaning_hint(result)
            if not meaning_hint and isinstance(result.get("word"), dict):
                meaning_hint = _fmt_meaning_hint(result["word"])
            if meaning_hint:
                print(f"  大概表示：{meaning_hint}")
            progress = result.get("progress") or {}
            if progress:
                step = progress.get("review_step")
                interval = (
                    f"（{REVIEW_INTERVALS_DAYS[step - 1]} 天周期）"
                    if isinstance(step, int) and 1 <= step <= len(REVIEW_INTERVALS_DAYS)
                    else ""
                )
                print(
                    f"  连续正确：{progress.get('streak_correct', 0)} | "
                    f"掌握状态：{_fmt_mastery(progress.get('mastery_status'))} | "
                    f"当前难度：{_fmt_level(progress.get('difficulty_level'))} | "
                    f"正确率：{_fmt_rate(progress.get('accuracy_rate'))}"
                )
                print(
                    f"  复习阶段：{step}{interval} | "
                    f"下次复习：{_fmt_date(progress.get('next_review_date'))}"
                )

        report = self._invoke(self.client.finish_session, sid)
        if report is _ERROR:
            report = self._invoke(self.client.get_session_report, sid)
        if isinstance(report, dict):
            self._print_session_report(report)

    def _handle_last_report(self) -> None:
        self._title("3.2 查看单次学习报告")
        sid = self._ask_optional_int("请输入会话 ID（回车查看最近一次，b 返回）：", low=1)
        if sid is _BACK:
            return
        if sid is None:
            sid = self.last_session_id
        if sid is None:
            print("本次程序尚未开始过背词会话，请输入已知会话 ID。")
            return
        data = self._invoke(self.client.get_session_report, sid)
        if isinstance(data, dict):
            self._print_session_report(data)

    @staticmethod
    def _handle_study_rules() -> None:
        MenuApp._title("3.3 题型与计分规则说明")
        print("四种题型：")
        for key, label in QUESTION_TYPES.items():
            print(f"  {key}. {label}")
        print(f"  0. 混合随机出题（单选 {QUESTION_OPTION_COUNT['single']} 个选项，"
              f"多选 {QUESTION_OPTION_COUNT['multi_min']}~{QUESTION_OPTION_COUNT['multi_max']} 个选项）")
        print("\n难度与分值（按单词字母长度初始定级，依据最近 "
              f"{DYNAMIC_DIFFICULTY_WINDOW} 次作答正确率动态调整）：")
        for level in sorted(SCORE_BY_LEVEL):
            upper = DIFFICULTY_LETTER_MAX.get(level, 999)
            upper_text = "不限" if upper >= 999 else f"≤{upper} 字母"
            print(f"  Lv.{level}（{upper_text}）：答对得 {SCORE_BY_LEVEL[level]} 分")
        print(
            f"  窗口正确率 ≥{DIFFICULTY_UP_THRESHOLD:.0%} 升级，"
            f"≤{DIFFICULTY_DOWN_THRESHOLD:.0%} 降级，范围 1~5 级"
        )
        print(f"  连续答对 {MASTERY_STREAK_THRESHOLD} 次进入掌握清单；"
              f"复习周期：{' / '.join(str(d) for d in REVIEW_INTERVALS_DAYS)} 天")

    # ------------------------------------------------------------------
    # 4. 学习效果报告
    # ------------------------------------------------------------------
    def _menu_reports(self) -> None:
        self._submenu(
            "4. 查询学习效果",
            [
                ("1", "总体统计"),
                ("2", "按天 / 星期 / 月统计"),
                ("3", "掌握清单"),
                ("4", "单单词学习详情"),
            ],
            {
                "1": self._handle_summary_report,
                "2": self._handle_stats_report,
                "3": self._handle_mastered_list,
                "4": self._handle_word_report,
            },
        )

    def _ask_filter_range(self) -> Any:
        """交互式收集可选的词本、起止日期；取消返回 _BACK。"""
        book_id = self._ask_optional_int("限定词本？输入词本 ID，回车不限（b 返回）：", low=1)
        if book_id is _BACK:
            return _BACK
        start_date = self._ask_date("起始日期 YYYY-MM-DD（回车不限，b 返回）：", allow_empty=True)
        if start_date is _BACK:
            return _BACK
        end_date = self._ask_date("结束日期 YYYY-MM-DD（回车不限，b 返回）：", allow_empty=True)
        if end_date is _BACK:
            return _BACK
        return book_id, start_date, end_date

    def _handle_summary_report(self) -> None:
        self._title("4.1 总体学习效果统计")
        filters = self._ask_filter_range()
        if filters is _BACK:
            return
        book_id, start_date, end_date = filters
        data = self._invoke(self.client.get_summary_report, book_id, start_date, end_date)
        if isinstance(data, dict):
            print(_SUB_LINE)
            if not data.get("total_questions") and not data.get("progress_word_count"):
                print("  暂无学习数据，以下统计为 0，开始背词后即可更新。")
            self._print_summary(data)

    def _handle_stats_report(self) -> None:
        self._title("4.2 按天 / 星期 / 月统计")
        print("  1. 按天（day）　2. 按星期（week）　3. 按月（month）")
        choice = self._ask_int("请选择统计粒度 1~3（默认 1）：", 1, 3, default=1)
        if choice is _BACK:
            return
        granularity = REPORT_GRANULARITIES[choice - 1]
        filters = self._ask_filter_range()
        if filters is _BACK:
            return
        book_id, start_date, end_date = filters
        data = self._invoke(
            self.client.get_stats_report, granularity, start_date, end_date, book_id
        )
        if not isinstance(data, dict):
            return
        print(f"\n统计粒度：{REPORT_GRANULARITY_LABELS[granularity]}（{granularity}）")
        print("总体汇总：")
        self._print_summary(data.get("summary") or {})
        periods = data.get("periods") or []
        print("\n分周期明细：")
        if not periods:
            print("暂无统计数据，完成答题后即可查看分周期明细。")
            return
        print(
            f"{'周期':<12} {'起止日期':<24} {'答题':>5} {'正确':>5} "
            f"{'正确率':>8} {'得分':>6} {'分钟':>6} {'词数':>5}"
        )
        print(_SUB_LINE)
        for period in periods:
            span = f"{period.get('start_date', '')} ~ {period.get('end_date', '')}"
            print(
                f"{str(period.get('period', '')):<12} {span:<24} "
                f"{period.get('total_questions', 0):>5} {period.get('correct_count', 0):>5} "
                f"{_fmt_rate(period.get('accuracy_rate')):>8} "
                f"{period.get('total_score', 0):>6} {period.get('study_minutes', 0):>6} "
                f"{period.get('unique_words', 0):>5}"
            )

    def _handle_mastered_list(self) -> None:
        self._title("4.3 掌握清单")
        book_id = self._ask_optional_int("限定词本？输入词本 ID，回车查全部（b 返回）：", low=1)
        if book_id is _BACK:
            return
        self._show_paginated(
            lambda page: self.client.get_mastered_words(wordbook_id=book_id, page=page),
            self._render_mastered_item,
            empty_text=f"暂无已掌握单词，连续答对 {MASTERY_STREAK_THRESHOLD} 次后可进入掌握清单。",
        )

    @staticmethod
    def _render_mastered_item(item: Dict[str, Any], no: int) -> None:
        print(
            f"{no}. ID={item.get('word_id')} | {item.get('word')} | "
            f"{_fmt_translations(item.get('translations'))} | "
            f"难度 {_fmt_level(item.get('difficulty_level'))} | "
            f"连续正确 {item.get('streak_correct', 0)} | "
            f"正确率 {_fmt_rate(item.get('accuracy_rate'))} | "
            f"总作答 {item.get('total_attempts', 0)}"
        )
        _print_meaning_hint(item, "    ")

    def _handle_word_report(self) -> None:
        self._title("4.4 单单词学习详情")
        word_id = self._choose_word_id()
        if word_id in (_BACK, _ERROR):
            return
        data = self._invoke(self.client.get_word_report, word_id)
        if not isinstance(data, dict):
            return
        print(f"单词：{data.get('word')}  |  释义：{_fmt_translations(data.get('translations'))}")
        _print_meaning_hint(data, "   ")
        print("\n学习进度：")
        progress = data.get("progress") or {}
        if progress:
            for key, label in (
                ("mastery_status", "掌握状态"),
                ("streak_correct", "连续正确"),
                ("difficulty_level", "当前难度"),
                ("total_attempts", "总作答次数"),
                ("correct_count", "正确次数"),
                ("accuracy_rate", "正确率"),
                ("review_step", "复习阶段"),
                ("next_review_date", "下次复习"),
                ("last_study_at", "最近学习"),
            ):
                value = progress.get(key)
                if key == "mastery_status":
                    value = _fmt_mastery(value)
                elif key == "difficulty_level":
                    value = _fmt_level(value)
                elif key == "accuracy_rate":
                    value = _fmt_rate(value)
                elif key in ("next_review_date", "last_study_at"):
                    value = _fmt_date(value)
                print(f"  {label}：{value if value is not None else '—'}")
        print("\n最近作答记录：")
        records = data.get("recent_records") or []
        if not records:
            print("暂无作答记录。")
            return
        for rec in records:
            flag = "正确" if rec.get("is_correct") else "错误"
            print(
                f"  {rec.get('studied_at')} | 题型 {rec.get('question_type')} | "
                f"{flag} | 得分 {rec.get('score', 0)} | 难度 {_fmt_level(rec.get('difficulty_level'))}"
            )

    # ------------------------------------------------------------------
    # 5. 进度与难度设置
    # ------------------------------------------------------------------
    def _menu_progress(self) -> None:
        self._submenu(
            "5. 进度与难度设置",
            [
                ("1", "查看难度分级与计分规则"),
                ("2", "查看学习进度列表"),
                ("3", "手动调整单词难度"),
                ("4", "查看难度分布"),
            ],
            {
                "1": self._handle_study_rules,
                "2": self._handle_progress_list,
                "3": self._handle_set_difficulty,
                "4": self._handle_difficulty_distribution,
            },
        )

    def _handle_progress_list(self) -> None:
        self._title("5.2 学习进度列表")
        book_id = self._ask_optional_int("按词本筛选？输入 ID，回车查全部（b 返回）：", low=1)
        if book_id is _BACK:
            return
        print("按掌握状态筛选：1 未学习 / 2 复习中 / 3 已掌握（回车查全部）")
        status_choice = self._ask_optional_int("请输入 1~3，回车不限（b 返回）：", low=1, high=3)
        if status_choice is _BACK:
            return
        mastery_status = status_choice - 1 if status_choice is not None else None
        self._show_paginated(
            lambda page: self.client.list_progress(book_id, mastery_status, page),
            self._render_progress_item,
            empty_text="暂无学习进度记录，开始背词后即可生成。",
        )

    @staticmethod
    def _render_progress_item(item: Dict[str, Any], no: int) -> None:
        print(
            f"{no}. ID={item.get('word_id')} | {item.get('word')} | "
            f"{_fmt_translations(item.get('translations'))} | "
            f"{_fmt_mastery(item.get('mastery_status'))} | "
            f"连续正确 {item.get('streak_correct', 0)} | "
            f"难度 {_fmt_level(item.get('difficulty_level'))} | "
            f"作答 {item.get('total_attempts', 0)} / 正确 {item.get('correct_count', 0)} | "
            f"正确率 {_fmt_rate(item.get('accuracy_rate'))} | "
            f"复习阶段 {item.get('review_step', 0)} | "
            f"下次复习 {_fmt_date(item.get('next_review_date'))}"
        )
        _print_meaning_hint(item, "    ")

    def _handle_set_difficulty(self) -> None:
        self._title("5.3 手动调整单词难度")
        word_id = self._choose_word_id()
        if word_id in (_BACK, _ERROR):
            return
        print("难度等级与答对分值：")
        for level in sorted(SCORE_BY_LEVEL):
            print(f"  {level}. Lv.{level} —— 答对得 {SCORE_BY_LEVEL[level]} 分")
        level = self._ask_int("请输入新的难度等级 1~5（b 返回）：", 1, 5)
        if level is _BACK:
            return
        data = self._invoke(self.client.update_word_difficulty, word_id, level)
        if isinstance(data, dict):
            print(
                f"调整成功：单词 ID={data.get('word_id')}，"
                f"难度已设为 {_fmt_level(data.get('difficulty_level'))}"
            )
            _print_meaning_hint(data, "   ")

    def _handle_difficulty_distribution(self) -> None:
        self._title("5.4 难度分布")
        book_id = self._ask_optional_int("按词本筛选？输入 ID，回车查全部（b 返回）：", low=1)
        if book_id is _BACK:
            return
        data = self._invoke(self.client.get_difficulty_distribution, book_id)
        if data is _ERROR:
            return
        rows = data if isinstance(data, list) else (data or {}).get("items", [])
        print(
            f"{'难度':<8} {'答对分值':>8} {'词条数':>8} {'进度记录':>8} {'已掌握':>8}"
        )
        print(_SUB_LINE)
        if not rows:
            print("暂无难度分布数据，请先导入词典。")
            return
        for row in rows:
            level = row.get("difficulty_level")
            print(
                f"{'Lv.' + str(level):<8} {SCORE_BY_LEVEL.get(level, '-'):>8} "
                f"{row.get('word_count', 0):>8} {row.get('progress_count', 0):>8} "
                f"{row.get('mastered_count', 0):>8}"
            )

    # ------------------------------------------------------------------
    # 6. 复习功能
    # ------------------------------------------------------------------
    def _menu_review(self) -> None:
        self._submenu(
            "6. 复习功能",
            [
                ("1", "今日到期复习词"),
                ("2", "复习周期计划分布（1/3/7/14/30/60 天）"),
                ("3", "复习专项练习"),
            ],
            {
                "1": self._handle_due_reviews,
                "2": self._handle_review_plan,
                "3": lambda: self._menu_study(fixed_source_type="review"),
            },
        )

    def _handle_due_reviews(self) -> None:
        self._title("6.1 今日到期复习词")
        book_id = self._ask_optional_int("按词本筛选？输入 ID，回车查全部（b 返回）：", low=1)
        if book_id is _BACK:
            return
        date = self._ask_date("复习日期 YYYY-MM-DD（回车默认今天，b 返回）：")
        if date is _BACK:
            return
        data = self._invoke(self.client.get_due_reviews, book_id, date)
        if not isinstance(data, dict):
            return
        items = data.get("items") or []
        print(f"日期：{data.get('date', date)} | 待复习：{data.get('total', len(items))} 词")
        if not items:
            print("今日暂无到期复习单词，可稍后再来或先导入新词。")
            return
        for index, item in enumerate(items, 1):
            step = item.get("review_step")
            interval = (
                f" / {REVIEW_INTERVALS_DAYS[step - 1]}天"
                if isinstance(step, int) and 1 <= step <= len(REVIEW_INTERVALS_DAYS)
                else ""
            )
            print(
                f"{index}. ID={item.get('word_id')} | {item.get('word')} | "
                f"{_fmt_translations(item.get('translations'))} | "
                f"难度 {_fmt_level(item.get('difficulty_level'))} | "
                f"复习阶段 {step}{interval} | 连续正确 {item.get('streak_correct', 0)} | "
                f"到期日 {_fmt_date(item.get('next_review_date'))}"
            )
            _print_meaning_hint(item, "    ")

    def _handle_review_plan(self) -> None:
        self._title("6.2 复习周期计划分布")
        book_id = self._ask_optional_int("按词本筛选？输入 ID，回车查全部（b 返回）：", low=1)
        if book_id is _BACK:
            return
        data = self._invoke(self.client.get_review_plan, book_id)
        if not isinstance(data, dict):
            return
        print("复习间隔表（天）：" + " / ".join(str(d) for d in REVIEW_INTERVALS_DAYS))
        print(f"今日到期：{data.get('due_today', 0)} 词    已掌握：{data.get('mastered_count', 0)} 词")
        print(f"\n{'复习阶段':<10} {'间隔天数':>8} {'单词数':>8}")
        print(_SUB_LINE)
        distribution = data.get("distribution") or []
        if not distribution:
            print("暂无复习分布数据，开始复习后即可生成。")
            return
        for row in distribution:
            print(
                f"{str(row.get('review_step', '-')):<10} "
                f"{row.get('interval_days', '-'):>8} {row.get('word_count', 0):>8}"
            )

    # ------------------------------------------------------------------
    # 7. 词本管理
    # ------------------------------------------------------------------
    def _menu_wordbooks(self) -> None:
        self._submenu(
            "7. 词本管理",
            [
                ("1", "查看词本列表"),
                ("2", "新建个人词本"),
                ("3", "重命名 / 修改描述"),
                ("4", "删除个人词本"),
            ],
            {
                "1": self._handle_list_wordbooks,
                "2": self._handle_create_wordbook,
                "3": self._handle_update_wordbook,
                "4": self._handle_delete_wordbook,
            },
        )

    def _handle_list_wordbooks(self) -> None:
        self._title("7.1 词本列表")
        self._all_wordbooks()

    def _handle_create_wordbook(self) -> None:
        self._title("7.2 新建个人词本")
        name = self._ask_text("请输入词本名称（输入 b 返回）：")
        if name is _BACK:
            return
        description = self._ask_text("请输入词本描述（可留空，输入 b 返回）：", allow_empty=True)
        if description is _BACK:
            return
        data = self._invoke(self.client.create_wordbook, name, description or None)
        if isinstance(data, dict):
            print(f"新建成功：ID={data.get('id')}，名称={data.get('name')}，描述={data.get('description') or '—'}")

    def _handle_update_wordbook(self) -> None:
        self._title("7.3 重命名 / 修改词本描述")
        book_id = self._choose_wordbook(writable_only=True)
        if book_id in (_BACK, _ERROR):
            return
        name = self._ask_text("新名称（回车保持原样，输入 b 返回）：", allow_empty=True)
        if name is _BACK:
            return
        description = self._ask_text("新描述（回车保持原样，输入 b 返回）：", allow_empty=True)
        if description is _BACK:
            return
        if not name and not description:
            print("未输入任何修改内容，已取消。")
            return
        data = self._invoke(
            self.client.update_wordbook,
            book_id,
            name or None,
            description or None,
        )
        if isinstance(data, dict):
            print(f"修改成功：ID={data.get('id')}，名称={data.get('name')}，描述={data.get('description') or '—'}")

    def _handle_delete_wordbook(self) -> None:
        self._title("7.4 删除个人词本")
        book_id = self._choose_wordbook(writable_only=True)
        if book_id in (_BACK, _ERROR):
            return
        if not self._ask_confirm(f"确认删除 ID={book_id} 的词本及其全部词条？此操作不可恢复。[y/N]："):
            print("已取消删除。")
            return
        data = self._invoke(self.client.delete_wordbook, book_id)
        if isinstance(data, dict):
            print(f"词本 ID={book_id} 已删除。")

    # ------------------------------------------------------------------
    # 8. 每日计划
    # ------------------------------------------------------------------
    def _menu_plans(self) -> None:
        self._submenu(
            "8. 每日计划",
            [
                ("1", "新建每日计划"),
                ("2", "查看计划列表"),
                ("3", "修改计划状态 / 参数"),
                ("4", "删除计划"),
                ("5", "查看今日任务（新词 + 复习词）"),
            ],
            {
                "1": self._handle_create_plan,
                "2": self._handle_list_plans,
                "3": self._handle_update_plan,
                "4": self._handle_delete_plan,
                "5": self._handle_plan_today,
            },
        )

    def _handle_create_plan(self) -> None:
        self._title("8.1 新建每日背词计划")
        book_id = self._choose_wordbook()
        if book_id in (_BACK, _ERROR):
            return
        total_words = self._ask_int("请输入计划总词数（正整数）：", low=1)
        if total_words is _BACK:
            return
        start_date = self._ask_date("起始日期 YYYY-MM-DD（回车默认今天）：")
        if start_date is _BACK:
            return
        plan_days = self._ask_int(
            f"计划天数（默认 {PLAN_DEFAULT_DAYS} 天）：", low=1, default=PLAN_DEFAULT_DAYS
        )
        if plan_days is _BACK:
            return
        name = self._ask_text("计划名称（可留空，输入 b 返回）：", allow_empty=True)
        if name is _BACK:
            return
        daily_new = math.ceil(total_words / plan_days)
        end = datetime.date.fromisoformat(start_date) + datetime.timedelta(days=plan_days - 1)
        print(
            f"预计：每日新词 {daily_new} 个，结束日期 {end.isoformat()}"
            "（以服务端计算结果为准）"
        )
        data = self._invoke(
            self.client.create_plan,
            book_id,
            total_words,
            start_date,
            plan_days,
            name or None,
        )
        if isinstance(data, dict):
            print("\n计划创建成功：")
            self._print_plan(data)

    def _handle_list_plans(self) -> None:
        self._title("8.2 计划列表")
        print("按状态筛选：1 进行中 / 2 已暂停 / 3 已完成（回车查全部）")
        choice = self._ask_optional_int("请输入 1~3，回车不限（b 返回）：", low=1, high=3)
        if choice is _BACK:
            return
        status = PLAN_STATUSES[choice - 1] if choice is not None else None
        plans = self._invoke(self.client.list_plans, status)
        if plans is _ERROR:
            return
        if not plans:
            print("暂无学习计划，请先新建计划。")
            return
        for plan in plans:
            self._print_plan(plan)

    def _handle_update_plan(self) -> None:
        self._title("8.3 修改计划状态 / 参数")
        plan_id = self._choose_plan_id()
        if plan_id in (_BACK, _ERROR):
            return
        print("状态：1 进行中(active) / 2 已暂停(paused) / 3 已完成(completed)（回车保持原样）")
        status_choice = self._ask_optional_int("请输入 1~3（b 返回）：", low=1, high=3)
        if status_choice is _BACK:
            return
        status = PLAN_STATUSES[status_choice - 1] if status_choice is not None else None
        total_words = self._ask_optional_int("新总词数（回车保持原样，b 返回）：", low=1)
        if total_words is _BACK:
            return
        plan_days = self._ask_optional_int("新计划天数（回车保持原样，b 返回）：", low=1)
        if plan_days is _BACK:
            return
        start_date = self._ask_date("新起始日期（回车保持原样，b 返回）：", allow_empty=True)
        if start_date is _BACK:
            return
        name = self._ask_text("新名称（回车保持原样，b 返回）：", allow_empty=True)
        if name is _BACK:
            return
        if all(x is None for x in (status, total_words, plan_days, start_date, name)):
            print("未输入任何修改内容，已取消。")
            return
        data = self._invoke(
            self.client.update_plan,
            plan_id,
            status,
            total_words,
            start_date,
            plan_days,
            name or None,
        )
        if isinstance(data, dict):
            print("\n计划修改成功：")
            self._print_plan(data)

    def _handle_delete_plan(self) -> None:
        self._title("8.4 删除计划")
        plan_id = self._choose_plan_id()
        if plan_id in (_BACK, _ERROR):
            return
        if not self._ask_confirm(f"确认删除 ID={plan_id} 的学习计划？[y/N]："):
            print("已取消删除。")
            return
        data = self._invoke(self.client.delete_plan, plan_id)
        if isinstance(data, dict):
            print(f"计划 ID={plan_id} 已删除。")

    def _handle_plan_today(self) -> None:
        self._title("8.5 查看计划今日任务")
        plan_id = self._choose_plan_id()
        if plan_id in (_BACK, _ERROR):
            return
        date = self._ask_date("查看日期 YYYY-MM-DD（回车默认今天）：")
        if date is _BACK:
            return
        data = self._invoke(self.client.get_plan_today, plan_id, date)
        if not isinstance(data, dict):
            return
        print(
            f"日期：{data.get('date', date)} | 计划新词：{data.get('planned_count', 0)} | "
            f"已完成：{data.get('completed_count', 0)}"
        )
        new_words = data.get("new_words") or []
        review_words = data.get("review_words") or []
        print(f"\n今日新词（{len(new_words)}）：")
        if not new_words:
            print("  暂无今日新词任务。")
        for index, word in enumerate(new_words, 1):
            print(
                f"  {index}. ID={word.get('word_id')} | {word.get('word')} | "
                f"{_fmt_translations(word.get('translations'))} | "
                f"难度 {_fmt_level(word.get('difficulty_level'))}"
            )
            _print_meaning_hint(word, "     ")
        print(f"\n到期复习词（{len(review_words)}）：")
        if not review_words:
            print("  暂无到期复习词任务。")
        for index, word in enumerate(review_words, 1):
            print(
                f"  {index}. ID={word.get('word_id')} | {word.get('word')} | "
                f"{_fmt_translations(word.get('translations'))} | "
                f"难度 {_fmt_level(word.get('difficulty_level'))}"
            )
            _print_meaning_hint(word, "     ")
