# -*- coding: utf-8 -*-
"""《我爱背单词》v1 P0 初版控制台菜单交互层（仅使用 Python 标准库）。

依据 v1/docs/00-P0契约.md 实现未登录菜单、登录后主菜单及 6 个功能子菜单。
覆盖词典导入与日志、单词查询、背单词、词本管理、软删除审计与恢复、查看当前用户；
各级菜单输入 b 返回上级，背词时输入 q 提前结束并生成单次报告。
"""

from __future__ import annotations

import getpass
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# 兼容脚本模式与模块模式两种导入方式
if __package__ in (None, ""):
    from api_client import (
        APIClient,
        APIError,
        ERROR_HINTS,
        IMPORT_FORMATS,
        IMPORT_MAX_BYTES,
        MASTERY_STATUS,
        QUERY_DIRECTIONS,
        QUERY_DIRECTION_LABELS,
        QUESTION_TYPES,
        SCORE_BY_LEVEL,
    )
else:
    from .api_client import (
        APIClient,
        APIError,
        ERROR_HINTS,
        IMPORT_FORMATS,
        IMPORT_MAX_BYTES,
        MASTERY_STATUS,
        QUERY_DIRECTIONS,
        QUERY_DIRECTION_LABELS,
        QUESTION_TYPES,
        SCORE_BY_LEVEL,
    )

_BACK = object()
_QUIT = object()
_ERROR = object()
_LINE = "=" * 68
_SUB_LINE = "-" * 68


class _SessionExpired(Exception):
    """内部信号：2001 登录过期，需逐级退出子菜单并退回未登录菜单。"""


def _fmt_translations(value: Any) -> str:
    """将 translations 列表或字符串统一为可读文本。"""
    if isinstance(value, (list, tuple)):
        return "；".join(str(item) for item in value if item)
    return str(value or "")


def _hint_of(item: Any) -> str:
    """读取中文大概表示；一律 .get("meaning_hint", "") 容错，空值返回空串。"""
    if not isinstance(item, dict):
        return ""
    value = item.get("meaning_hint", "")
    return str(value).strip() if value is not None else ""


def _print_meaning_hint(item: Any, indent: str = "   ") -> None:
    """有大概表示时另起一行显示，空值不打印多余空行。"""
    hint = _hint_of(item)
    if hint:
        print(f"{indent}大概表示：{hint}")


def _fmt_mastery(value: Any) -> str:
    try:
        return MASTERY_STATUS.get(int(value), str(value))
    except (TypeError, ValueError):
        return "—"


def _fmt_level(value: Any) -> str:
    try:
        level = int(value)
    except (TypeError, ValueError):
        return "—"
    score = SCORE_BY_LEVEL.get(level, "?")
    return f"Lv.{level}（{score}分）"


def _fmt_rate(value: Any) -> str:
    try:
        rate = float(value or 0)
    except (TypeError, ValueError):
        return "0.0%"
    if 0 < rate <= 1:
        rate *= 100
    return f"{rate:.1f}%"


def _extract_items(data: Any) -> List[Dict[str, Any]]:
    """从分页对象或列表中提取条目。"""
    if isinstance(data, dict):
        items = data.get("items")
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _option_range(options: Sequence[Any]) -> str:
    """根据选项 key 列表生成如 A~D 的范围描述。"""
    keys = [str(opt.get("key", "")) for opt in options if isinstance(opt, dict) and opt.get("key")]
    if not keys:
        return "A~D"
    return keys[0] if len(keys) == 1 else f"{keys[0]}~{keys[-1]}"


class MenuApp:
    """控制台菜单应用，持有 APIClient 并驱动各级子菜单。"""

    def __init__(self, client: Optional[APIClient] = None) -> None:
        self.client = client or APIClient()
        self.last_session_id: Optional[int] = None

    # ------------------------------------------------------------------
    # 通用显示、输入与错误处理
    # ------------------------------------------------------------------
    def run(self) -> None:
        """主循环：未登录菜单 <-> 登录后主菜单，2001 时自动退回未登录态。"""
        print("=" * 68)
        print("  《我爱背单词》v1 P0 初版")
        print(f"  后端地址：{self.client.base_url}")
        print("=" * 68)
        try:
            while True:
                try:
                    if not self.client.is_logged_in:
                        result = self._guest_menu()
                    else:
                        result = self._logged_menu()
                    if result == "exit":
                        print("感谢使用《我爱背单词》，再见！")
                        return
                except _SessionExpired:
                    self.client.logout_local()
                    print("\n[错误 2001] 登录已过期，已退回未登录菜单，请重新登录。")
                    print(f"  {ERROR_HINTS[2001]}")
        except (EOFError, KeyboardInterrupt):
            print("\n已结束程序，再见！")

    def _title(self, text: str) -> None:
        print("\n" + _LINE)
        print(f"  {text}")
        print(_LINE)

    def _invoke(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """统一捕获 APIError，打印中文错误与边界提示；2001 触发退回未登录态。"""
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

    def _ask_text(self, prompt: str, allow_empty: bool = False) -> Any:
        """读取一行文本；输入 b/back/返回 返回 _BACK 哨兵。"""
        try:
            while True:
                raw = input(prompt).strip()
                if raw.lower() in ("b", "back", "返回"):
                    return _BACK
                if not raw:
                    if allow_empty:
                        return ""
                    print("输入不能为空，请重新输入（输入 b 返回上级）。")
                    continue
                return raw
        except (EOFError, KeyboardInterrupt):
            print()
            return _BACK

    def _ask_int(self, prompt: str, allow_empty: bool = False) -> Any:
        """读取整数；非法输入循环提示，不会中断菜单。"""
        try:
            while True:
                raw = input(prompt).strip()
                if raw.lower() in ("b", "back", "返回"):
                    return _BACK
                if not raw:
                    if allow_empty:
                        return None
                    print("输入不能为空，请重新输入（输入 b 返回上级）。")
                    continue
                try:
                    return int(raw)
                except ValueError:
                    print("请输入有效数字（输入 b 返回上级）。")
        except (EOFError, KeyboardInterrupt):
            print()
            return _BACK

    def _submenu(
        self,
        title: str,
        items: Sequence[Tuple[str, str]],
        handlers: Dict[str, Callable[[], None]],
    ) -> None:
        """通用子菜单循环；输入 0 或 b 返回上级。"""
        while True:
            self._title(title)
            for key, label in items:
                print(f"  {key}. {label}")
            print("  0. 返回上级（或输入 b）")
            choice = input("\n请选择功能编号：").strip()
            if choice in ("0", "b", "B", "back", "返回"):
                return
            if choice in handlers:
                handlers[choice]()
            else:
                print("无效选择，请重新输入（输入 0 或 b 返回上级）。")

    # ------------------------------------------------------------------
    # 未登录菜单
    # ------------------------------------------------------------------
    def _guest_menu(self) -> str:
        """未登录菜单：1 注册 / 2 登录 / 0 退出程序。"""
        while True:
            self._title("《我爱背单词》v1 P0 — 未登录")
            print("  1. 注册")
            print("  2. 登录")
            print("  0. 退出程序")
            choice = input("\n请选择功能编号：").strip()
            if choice == "1":
                self._register()
            elif choice == "2":
                if self._login():
                    return "logged"
            elif choice == "0":
                return "exit"
            elif choice.lower() in ("b", "back", "返回"):
                print("已是最上层菜单，输入 0 可退出程序。")
            else:
                print("无效选择，请重新输入（输入 0 退出程序）。")

    def _register(self) -> None:
        """用户注册。"""
        self._title("用户注册")
        username = self._ask_text("请输入用户名：")
        if username is _BACK:
            return
        if " " in username:
            print("用户名不能包含空格，请重新输入。")
            return
        try:
            password = getpass.getpass("请输入密码：").strip()
            if not password:
                print("密码不能为空，注册已取消。")
                return
        except (EOFError, KeyboardInterrupt):
            print("\n注册已取消。")
            return
        nickname = self._ask_text("请输入昵称（可留空）：", allow_empty=True)
        if nickname is _BACK:
            return
        data = self._invoke(self.client.register, username, password, nickname or None)
        if data is _ERROR:
            return
        print("\n注册成功！请登录后再使用。")
        if isinstance(data, dict):
            print(f"  用户编号：{data.get('users_id', '—')}")
            print(f"  用户名：{data.get('username', username)}")
            print(f"  昵称：{data.get('nickname') or '—'}")

    def _login(self) -> bool:
        """用户登录；成功后内存保存 token。"""
        self._title("用户登录")
        username = self._ask_text("请输入用户名：")
        if username is _BACK:
            return False
        try:
            password = getpass.getpass("请输入密码：").strip()
            if not password:
                print("密码不能为空，登录已取消。")
                return False
        except (EOFError, KeyboardInterrupt):
            print("\n登录已取消。")
            return False
        data = self._invoke(self.client.login, username, password)
        if data is _ERROR:
            return False
        print("\n登录成功！")
        user = data.get("user") if isinstance(data, dict) else None
        if isinstance(user, dict):
            print(f"  欢迎你，{user.get('nickname') or user.get('username') or username}")
        else:
            print(f"  欢迎你，{username}")
        return True

    # ------------------------------------------------------------------
    # 登录后主菜单
    # ------------------------------------------------------------------
    def _logged_menu(self) -> str:
        """登录后主菜单：1 词典导入 / 2 单词查询 / 3 背单词 / 4 词本管理 / 5 审计恢复 / 6 查看当前用户 / 0 退出。"""
        handlers: Dict[str, Callable[[], None]] = {
            "1": self._import_menu,
            "2": self._query_words,
            "3": self._study_words,
            "4": self._wordbook_menu,
            "5": self._audit_menu,
            "6": self._show_me,
        }
        while True:
            self._title("《我爱背单词》v1 P0 — 主菜单")
            user = self.client.user or {}
            if isinstance(user, dict) and user.get("username"):
                print(f"  当前用户：{user.get('nickname') or user.get('username')}（{user.get('username')}）")
            print("  1. 词典导入（上传词典文件、查看导入日志）")
            print("  2. 单词查询（英查中 / 中查英 / 自动识别）")
            print("  3. 背单词（选题本与题型、即时反馈、单次报告）")
            print("  4. 词本管理（列表、新建）")
            print("  5. 软删除审计与恢复（查看已删除记录、按编号恢复）")
            print("  6. 查看当前用户")
            print("  0. 退出登录 / 结束程序")
            choice = input("\n请选择功能编号（输入 b 返回上级）：").strip()
            if choice in handlers:
                handlers[choice]()
            elif choice == "0" or choice.lower() in ("b", "back", "返回"):
                action = self._exit_menu()
                if action == "logout":
                    return "guest"
                if action == "exit":
                    return "exit"
            else:
                print("无效选择，请重新输入。")

    def _exit_menu(self) -> str:
        """退出确认：退出登录 / 结束程序 / 返回主菜单。"""
        while True:
            print("\n" + _SUB_LINE)
            print("  1. 退出登录（返回未登录菜单）")
            print("  2. 结束程序")
            print("  b. 返回主菜单")
            print(_SUB_LINE)
            choice = input("请选择操作：").strip()
            if choice == "1":
                self._invoke(self.client.logout)
                print("已退出登录。")
                return "logout"
            if choice == "2":
                self._invoke(self.client.logout)
                return "exit"
            if choice.lower() in ("b", "back", "返回"):
                return "back"
            print("无效选择，请重新输入（输入 b 返回主菜单）。")

    # ------------------------------------------------------------------
    # 公共选择工具
    # ------------------------------------------------------------------
    def _choose_wordbook(self, purpose: str) -> Any:
        """展示词本列表并让用户选择编号；返回词本字典或 _BACK / _ERROR。"""
        data = self._invoke(self.client.list_wordbooks)
        if data is _ERROR:
            return _ERROR
        books = _extract_items(data)
        if not books:
            print("暂无词本数据，请先在「词本管理」中新建个人词本。")
            return _BACK
        print(f"\n可用词本（{purpose}）：")
        for book in books:
            tag = "公共只读" if book.get("is_system") else "个人"
            print(
                f"  #{book.get('id', '—')}  {book.get('name', '—')} "
                f"[{tag}]  词条数：{book.get('word_count', 0)}"
            )
        while True:
            book_id = self._ask_int("请选择词本编号（输入 b 返回上级）：")
            if book_id is _BACK:
                return _BACK
            for book in books:
                if str(book.get("id")) == str(book_id):
                    return book
            print("词本编号不存在，请重新选择（输入 b 返回上级）。")

    # ------------------------------------------------------------------
    # 1. 词典导入与导入日志
    # ------------------------------------------------------------------
    def _import_menu(self) -> None:
        """词典导入子菜单。"""
        self._submenu(
            "词典导入",
            [
                ("1", "上传词典文件（.txt / .csv，≤10MB）"),
                ("2", "查看导入日志"),
            ],
            {"1": self._do_import, "2": self._import_logs},
        )

    def _do_import(self) -> None:
        """选择个人词本并上传本地词典文件。"""
        book = self._choose_wordbook("导入目标")
        if book is _BACK or book is _ERROR:
            return
        if book.get("is_system"):
            print(
                "\n[错误 2002] 公共词本只读，不能导入词条；"
                "请先新建个人词本，再向个人词本导入。"
            )
            return
        file_path = self._ask_text(
            f"请输入本地词典文件路径（支持 .{ ' / .'.join(IMPORT_FORMATS) }，"
            f"不超过 {IMPORT_MAX_BYTES // 1024 // 1024}MB；输入 b 返回）："
        )
        if file_path is _BACK:
            return
        data = self._invoke(self.client.import_words, int(book["id"]), file_path)
        if data is _ERROR:
            return
        if not isinstance(data, dict):
            print("导入完成。")
            return
        print("\n导入完成：")
        print(f"  词本：{book.get('name', '—')}")
        print(f"  总行数：{data.get('total_rows', 0)}")
        print(f"  成功行数：{data.get('success_rows', 0)}")
        print(f"  失败行数：{data.get('failed_rows', 0)}")
        print(f"  状态：{data.get('status', '—')}")
        detail = data.get("error_detail", "")
        if detail:
            print(f"  错误详情：{detail}")

    def _import_logs(self) -> None:
        """分页查看导入日志。"""
        page = self._ask_int("请输入页码（默认 1，输入 b 返回）：", allow_empty=True)
        if page is _BACK:
            return
        page = 1 if page is None or page < 1 else page
        data = self._invoke(self.client.get_import_logs, page, 20)
        if data is _ERROR:
            return
        logs = _extract_items(data)
        if not logs:
            print("暂无数据（暂无导入日志）。")
            return
        total = data.get("total", len(logs)) if isinstance(data, dict) else len(logs)
        print(f"\n导入日志（共 {total} 条，第 {page} 页）：")
        for log in logs:
            print(
                f"  #{log.get('id', '—')} {log.get('file_name', '—')} "
                f"[{log.get('file_format', '—')}] "
                f"总 {log.get('total_rows', 0)} / 成功 {log.get('success_rows', 0)} / "
                f"失败 {log.get('failed_rows', 0)} "
                f"状态 {log.get('status', '—')} {log.get('created_at', '')}"
            )
            detail = log.get("error_detail", "")
            if detail:
                print(f"    错误详情：{detail}")

    # ------------------------------------------------------------------
    # 2. 单词查询
    # ------------------------------------------------------------------
    def _query_words(self) -> None:
        """按关键词与方向查词，展示释义、音标、词性、难度、掌握状态与大概表示。"""
        self._title("单词查询")
        keyword = self._ask_text("请输入查询关键词（输入 b 返回上级）：")
        if keyword is _BACK:
            return
        print("  查询方向：1 自动识别 / 2 英查中 / 3 中查英")
        choice = self._ask_int("请选择方向编号（默认 1，输入 b 返回）：", allow_empty=True)
        if choice is _BACK:
            return
        direction = QUERY_DIRECTIONS[0] if choice in (None, 1) else (
            QUERY_DIRECTIONS[1] if choice == 2 else (
                QUERY_DIRECTIONS[2] if choice == 3 else None
            )
        )
        if direction is None:
            print("方向编号无效，已使用自动识别。")
            direction = QUERY_DIRECTIONS[0]
        raw_book = self._ask_text("词本编号（留空表示全部词本，输入 b 返回）：", allow_empty=True)
        if raw_book is _BACK:
            return
        book_id: Optional[int] = None
        if raw_book:
            try:
                book_id = int(raw_book)
            except ValueError:
                print("词本编号无效，请输入数字。")
                return
        page = self._ask_int("请输入页码（默认 1，输入 b 返回）：", allow_empty=True)
        if page is _BACK:
            return
        page = 1 if page is None or page < 1 else page

        data = self._invoke(
            self.client.query_words, keyword, direction, book_id, page, 20
        )
        if data is _ERROR:
            return
        items = _extract_items(data)
        if not items:
            print("暂无数据（未找到匹配的单词）。")
            return
        total = data.get("total", len(items)) if isinstance(data, dict) else len(items)
        print(f"\n查询结果：共 {total} 条，第 {page} 页（{QUERY_DIRECTION_LABELS.get(direction, direction)}）")
        print(_SUB_LINE)
        for item in items:
            print(
                f"  {item.get('word', '—')}  "
                f"音标：{item.get('phonetic') or '—'}  "
                f"词性：{item.get('part_of_speech') or '—'}"
            )
            print(f"    释义：{_fmt_translations(item.get('translations')) or '—'}")
            print(
                f"    难度：{_fmt_level(item.get('difficulty_level'))}  "
                f"掌握状态：{_fmt_mastery(item.get('mastery_status'))}"
            )
            example = item.get("example", "")
            if example:
                print(f"    例句：{example}")
            _print_meaning_hint(item, indent="    ")

    # ------------------------------------------------------------------
    # 3. 背单词
    # ------------------------------------------------------------------
    def _study_words(self) -> None:
        """选择词本、题型与题量，逐题作答并输出单次报告。"""
        self._title("背单词")
        book = self._choose_wordbook("练习词本")
        if book is _BACK or book is _ERROR:
            return
        print("\n题型：0 混合 / 1 中文选英文（单选） / 2 中文选英文（多选）")
        print("           3 英文选中文（单选） / 4 英文选中文（多选）")
        while True:
            qtype = self._ask_int("请选择题型编号（0~4，输入 b 返回）：")
            if qtype is _BACK:
                return
            if qtype in (0, 1, 2, 3, 4):
                break
            print("题型编号需为 0~4，请重新输入。")
        while True:
            count = self._ask_int("请输入题量（正整数，输入 b 返回）：")
            if count is _BACK:
                return
            if count is not None and count > 0:
                break
            print("题量需为正整数，请重新输入。")

        mnemonic_raw = input(
            "是否开启助记模式，在题干与反馈中显示「大概表示」？默认关闭以保证测试效度 [y/N]："
        ).strip().lower()
        mnemonic_mode = mnemonic_raw in ("y", "yes", "是")

        data = self._invoke(
            self.client.create_study_session, int(book["id"]), qtype, count, mnemonic_mode
        )
        if data is _ERROR:
            return
        study_sessions_id = data.get("study_sessions_id") if isinstance(data, dict) else None
        if study_sessions_id is None:
            print("创建练习会话失败：返回数据缺少 study_sessions_id。")
            return
        self.last_session_id = study_sessions_id
        print(
            f"\n已开始背单词（会话 #{study_sessions_id}，助记模式={'开启' if mnemonic_mode else '关闭'}），"
            "输入 q 可提前结束并生成报告。"
        )
        self._study_loop(study_sessions_id, qtype, count)

    def _study_loop(self, study_sessions_id: int, requested_type: int, count: int) -> None:
        """逐题拉取、展示题干与选项、校验答案、即时反馈，结束后生成报告。"""
        index = 0
        total_score = 0
        downgrade_shown = False
        while index < count:
            next_data = self._invoke(self.client.get_next_question, study_sessions_id)
            if next_data is _ERROR:
                return
            if not isinstance(next_data, dict) or next_data.get("finished") or not next_data.get("question"):
                print("\n本次练习已结束，正在生成单次报告……")
                break
            question = next_data["question"]
            if not isinstance(question, dict):
                print("题目数据格式异常，已结束本次练习。")
                break
            index += 1
            options = question.get("options") or []
            if not isinstance(options, list):
                options = []
            option_keys = {
                str(opt.get("key", "")).upper()
                for opt in options
                if isinstance(opt, dict) and opt.get("key")
            }
            actual_type = question.get("question_type")
            # 降级提示：会话指定 2/4 多选，但实际返回 1/3 单选
            if requested_type in (2, 4) and actual_type in (1, 3) and not downgrade_shown:
                actual_label = QUESTION_TYPES.get(int(actual_type), f"题型 {actual_type}")
                print(
                    f"\n[提示] 词库条件不足，题型已由 {QUESTION_TYPES[requested_type]} "
                    f"降级为「{actual_label}」，实际选项范围：{_option_range(options)}"
                )
                downgrade_shown = True
            actual_label = QUESTION_TYPES.get(int(actual_type)) if isinstance(actual_type, int) else None
            multi_select = bool(
                question.get("multi_select", actual_type in (2, 4))
            )
            print("\n" + _SUB_LINE)
            print(f"  第 {index} 题" + (f"  |  {actual_label}" if actual_label else ""))
            if options:
                print(f"  选项范围：{_option_range(options)}（{'多选' if multi_select else '单选'}）")
            print(f"  {question.get('prompt', '')}")
            # 题干显示大概表示；空值不产生多余空行
            _print_meaning_hint(question, indent="  ")
            for opt in options:
                if isinstance(opt, dict):
                    print(f"    {opt.get('key', '?')}. {opt.get('text', '')}")

            started = time.monotonic()
            answer = self._ask_answer(option_keys, multi_select)
            if answer is _QUIT or answer is _BACK:
                # q 提前结束并生成报告；b 返回上级菜单并生成报告
                print(
                    "\n已提前结束，正在生成单次报告……"
                    if answer is _QUIT
                    else "\n已返回上级菜单，正在生成单次报告……"
                )
                break
            duration_ms = int((time.monotonic() - started) * 1000)
            result = self._invoke(
                self.client.submit_answer,
                study_sessions_id,
                question.get("question_id", ""),
                answer,
                duration_ms,
            )
            if result is _ERROR:
                return
            if not isinstance(result, dict):
                print("答题反馈格式异常，已结束本次练习。")
                break
            is_correct = bool(result.get("is_correct"))
            score = int(result.get("score") or 0)
            total_score += score
            correct_keys = result.get("correct_keys") or []
            correct_text = "、".join(str(key) for key in correct_keys) or "—"
            print("\n" + _SUB_LINE)
            print(f"  反馈：{'回答正确' if is_correct else '回答错误'}")
            if not is_correct:
                print(f"  正确答案：{correct_text}")
            print(f"  本题得分：{score} 分（累计 {total_score} 分）")
            print(f"  连续正确次数：{result.get('streak_correct', 0)}")
            print(f"  掌握状态：{_fmt_mastery(result.get('mastery_status'))}")
            # 答题反馈中同样显示大概表示，优先取反馈字段，回退到题干字段
            feedback_hint = _hint_of(result) or _hint_of(question)
            if feedback_hint:
                print(f"  大概表示：{feedback_hint}")
        self._finish_and_report(study_sessions_id)

    def _ask_answer(self, option_keys: set[str], multi_select: bool) -> Any:
        """读取单选字母或逗号分隔的多选字母；输入 q/b 返回 _BACK 哨兵。"""
        example = "A,C" if multi_select else "A"
        while True:
            raw = input(f"\n请输入答案（{'多选' if multi_select else '单选'}如 {example}；输入 q 提前结束）：").strip()
            if raw.lower() in ("q", "quit"):
                return _QUIT
            if raw.lower() in ("b", "back", "返回"):
                return _BACK
            parts = [part.strip().upper() for part in raw.replace("，", ",").replace(" ", ",").split(",") if part.strip()]
            if not parts:
                print("答案不能为空，请重新输入（输入 q 提前结束）。")
                continue
            if any(part not in option_keys for part in parts):
                valid = "/".join(sorted(option_keys)) or "A~F"
                print(f"答案超出选项范围（可用：{valid}），请重新输入。")
                continue
            if not multi_select and len(parts) > 1:
                print("本题为单选，请输入一个选项字母。")
                continue
            return parts

    def _finish_and_report(self, study_sessions_id: int) -> None:
        """结束会话并打印单次报告（#13 + #14）。"""
        self._invoke(self.client.finish_session, study_sessions_id)
        data = self._invoke(self.client.get_session_report, study_sessions_id)
        if data is _ERROR or not isinstance(data, dict):
            return
        print("\n" + _LINE)
        print("  单次学习报告")
        print(_LINE)
        print(f"  会话编号：{data.get('study_sessions_id', study_sessions_id)}")
        print(f"  题目总数：{data.get('total_questions', 0)}")
        print(f"  答对题数：{data.get('correct_count', 0)}")
        print(f"  正确率：{_fmt_rate(data.get('accuracy_rate'))}")
        print(f"  总得分：{data.get('total_score', 0)}")
        print(f"  学习时长：{data.get('duration_minutes', 0)} 分钟")
        records = data.get("records")
        if isinstance(records, list) and records:
            print(_SUB_LINE)
            print("  逐题明细：")
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                user_answer = rec.get("user_answer_json") or rec.get("user_answer") or []
                if isinstance(user_answer, list):
                    user_answer = ",".join(str(item) for item in user_answer)
                print(
                    f"    #{rec.get('id', '—')} 题型 {rec.get('question_type', '—')}  "
                    f"作答 {str(user_answer or '—')}  "
                    f"{'正确' if rec.get('is_correct') else '错误'}  "
                    f"得分 {rec.get('score', 0)}"
                )
                _print_meaning_hint(rec, indent="      ")

    # ------------------------------------------------------------------
    # 4. 词本管理
    # ------------------------------------------------------------------
    def _wordbook_menu(self) -> None:
        """词本管理子菜单：列表、新建。"""
        self._submenu(
            "词本管理",
            [
                ("1", "词本列表"),
                ("2", "新建个人词本"),
            ],
            {"1": self._list_wordbooks, "2": self._create_wordbook},
        )

    def _list_wordbooks(self) -> None:
        """展示可访问词本列表。"""
        data = self._invoke(self.client.list_wordbooks)
        if data is _ERROR:
            return
        books = _extract_items(data)
        if not books:
            print("暂无数据（暂无词本）。")
            return
        print(f"\n词本列表（共 {len(books)} 个）：")
        for book in books:
            tag = "公共只读" if book.get("is_system") else "个人"
            desc = book.get("description", "")
            print(
                f"  #{book.get('id', '—')}  {book.get('name', '—')} [{tag}]  "
                f"词条数：{book.get('word_count', 0)}"
                + (f"  说明：{desc}" if desc else "")
            )

    def _create_wordbook(self) -> None:
        """新建个人词本。"""
        self._title("新建个人词本")
        name = self._ask_text("请输入词本名称：")
        if name is _BACK:
            return
        description = self._ask_text("请输入词本说明（可留空）：", allow_empty=True)
        if description is _BACK:
            return
        data = self._invoke(self.client.create_wordbook, name, description or None)
        if data is _ERROR:
            return
        print("\n新建词本成功：")
        if isinstance(data, dict):
            print(f"  编号：{data.get('id', '—')}")
            print(f"  名称：{data.get('name', name)}")
            print(f"  系统词本：{'是' if data.get('is_system') else '否'}")
            print(f"  词条数：{data.get('word_count', 0)}")

    # ------------------------------------------------------------------
    # 5. 软删除审计与恢复（#18、#19）
    # ------------------------------------------------------------------
    def _audit_menu(self) -> None:
        """软删除审计子菜单：列出已删除记录、按编号恢复。"""
        self._submenu(
            "软删除审计与恢复",
            [
                ("1", "查看已软删除记录"),
                ("2", "恢复一条已软删除记录"),
            ],
            {"1": self._list_deleted, "2": self._restore_deleted},
        )

    def _list_deleted(self) -> None:
        """列出当前用户在指定表中可见的已软删除记录。"""
        self._title("查看已软删除记录")
        tables = APIClient.AUDIT_TABLES
        print("  可选表：" + " / ".join(tables))
        table = self._ask_text("请输入表名（默认 wordbooks）：", allow_empty=True)
        if table is _BACK:
            return
        table = (table or "wordbooks").strip()
        if table not in tables:
            print("不支持的表名，请输入上方列出的表名。")
            return
        data = self._invoke(self.client.list_deleted_audit, table, 50)
        if data is _ERROR or not isinstance(data, dict):
            return
        items = _extract_items(data)
        print(f"\n已软删除记录（表 {table}，共 {len(items)} 条）：")
        if not items:
            print("  暂无已删除记录。")
            return
        for item in items[:20]:
            brief = (
                str(item.get("name") or item.get("word") or item.get("file_name")
                    or item.get("username") or item.get("question_type") or "")
            )
            print(
                f"  #{item.get('id', '—')}  {brief}  删除时间：{item.get('deleted_at', '—')}"
            )
        if len(items) > 20:
            print(f"  …… 其余 {len(items) - 20} 条未展示，可通过恢复功能按编号操作。")

    def _restore_deleted(self) -> None:
        """按表名与编号恢复一条软删除记录。"""
        self._title("恢复已软删除记录")
        tables = APIClient.AUDIT_TABLES
        print("  可选表：" + " / ".join(tables))
        table = self._ask_text("请输入表名（默认 wordbooks）：", allow_empty=True)
        if table is _BACK:
            return
        table = (table or "wordbooks").strip()
        if table not in tables:
            print("不支持的表名，请输入上方列出的表名。")
            return
        row_id = self._ask_int("请输入待恢复记录编号：")
        if row_id is _BACK or row_id is None:
            return
        data = self._invoke(self.client.restore_deleted, table, int(row_id))
        if data is _ERROR:
            return
        if isinstance(data, dict) and data.get("restored"):
            print(f"\n恢复成功：表 {table} 的 #{row_id} 记录已恢复。")

    # ------------------------------------------------------------------
    # 6. 查看当前用户
    # ------------------------------------------------------------------
    def _show_me(self) -> None:
        """调用 GET /api/auth/me 展示当前用户信息。"""
        self._title("当前用户信息")
        data = self._invoke(self.client.get_me)
        if data is _ERROR or not isinstance(data, dict):
            return
        print(f"  用户编号：{data.get('users_id', '—')}")
        print(f"  用户名：{data.get('username', '—')}")
        print(f"  昵称：{data.get('nickname') or '—'}")
        if data.get("last_login_at"):
            print(f"  上次登录：{data['last_login_at']}")
