# -*- coding: utf-8 -*-
"""《我爱背单词》REST API 客户端（仅使用 Python 标准库）。

按 docs/00-契约.md 第 3 节实现全部 30 个接口，按第 5 节集中定义枚举与算法常量。
统一解析 {"code", "message", "data"} 响应包装；非 0 时抛出 APIError 并给出中文提示。
所有返回词条信息的接口（含 API 13 出题接口返回的 question 对象）均携带
meaning_hint（中文大概表示 / 形象助记）字段；前端读取时按 .get("meaning_hint", "") 容错。
"""

from __future__ import annotations

import json
import os
import uuid
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

# ---------------------------------------------------------------------------
# 服务地址与常量（与契约第 5 节保持一致）
# ---------------------------------------------------------------------------
DEFAULT_API_BASE_URL = "http://127.0.0.1:8000"

QUESTION_TYPES = {
    1: "根据中文意思选择合适的单词（单选英文）",
    2: "根据中文意思多项选择单词（多选英文）",
    3: "根据英文选择合适的中文意思（单选中文）",
    4: "根据英文多项选择合适的中文意思（多选中文）",
}
QUESTION_OPTION_COUNT = {"single": 4, "multi_min": 4, "multi_max": 6}

MASTERY_STATUS = {0: "未学习", 1: "复习中", 2: "已掌握"}
SOURCE_TYPES = ("new", "review", "plan", "practice")
SOURCE_TYPE_LABELS = {
    "new": "新词",
    "review": "复习词",
    "plan": "计划词",
    "practice": "练习词",
}
PLAN_STATUSES = ("active", "paused", "completed")
PLAN_STATUS_LABELS = {"active": "进行中", "paused": "已暂停", "completed": "已完成"}
REPORT_GRANULARITIES = ("day", "week", "month")
REPORT_GRANULARITY_LABELS = {"day": "按天", "week": "按星期", "month": "按月"}
QUERY_DIRECTIONS = ("auto", "en2zh", "zh2en")
QUERY_DIRECTION_LABELS = {"auto": "自动识别", "en2zh": "英文查中文", "zh2en": "中文查英文"}
IMPORT_FORMATS = ("txt", "csv")

DIFFICULTY_LETTER_MAX = {1: 4, 2: 6, 3: 8, 4: 10, 5: 999}  # 上界，初始定级用
SCORE_BY_LEVEL = {1: 10, 2: 20, 3: 30, 4: 40, 5: 50}
MASTERY_STREAK_THRESHOLD = 3      # 连续 3 次正确进入掌握清单
REVIEW_INTERVALS_DAYS = [1, 3, 7, 14, 30, 60]
DYNAMIC_DIFFICULTY_WINDOW = 10    # 最近 N 次作答窗口
DIFFICULTY_UP_THRESHOLD = 0.80
DIFFICULTY_DOWN_THRESHOLD = 0.40
PLAN_DEFAULT_DAYS = 30
SESSION_TOKEN_TTL_DAYS = 7
IMPORT_MAX_BYTES = 10 * 1024 * 1024

ERROR_MESSAGES = {
    0: "成功",
    1001: "参数错误，请检查输入内容",
    1002: "用户名已存在，请更换用户名",
    2001: "登录已过期，请重新登录",
    2002: "无权限执行此操作（公共词本只读或无权访问该资源）",
    3001: "请求的资源不存在",
    3002: "词本或单词已存在，发生冲突",
    4001: "文件格式或解析错误（仅支持 .txt / .csv，单文件不超过 10MB）",
    5000: "服务内部错误，请稍后重试",
}

# 错误码对应的中文补充提示（菜单层展示，不改变 API 返回与调用签名）
ERROR_HINTS = {
    4001: (
        "上传要求：仅支持 .txt / .csv 格式的词典文件，单文件不超过 "
        f"{IMPORT_MAX_BYTES / 1024 / 1024:.0f}MB；请检查文件后缀、大小、"
        "编码（UTF-8/GBK）与内容格式后重试。"
    ),
    2002: (
        "公共词本只读，不能修改、删除或导入词条；请先新建个人词本后再试，"
        "或确认操作的是本人词本与数据。"
    ),
    2001: "本地令牌已清除，即将自动返回未登录菜单，请重新登录后再继续。",
}


class APIError(Exception):
    """接口业务错误或网络异常。"""

    def __init__(
        self,
        code: int,
        message: str,
        data: Any = None,
        http_status: Optional[int] = None,
    ) -> None:
        self.code = code
        self.message = message or ERROR_MESSAGES.get(code, "请求失败")
        self.data = data
        self.http_status = http_status
        super().__init__(f"[{code}] {self.message}")


class APIClient:
    """《我爱背单词》HTTP API 客户端，登录后在内存中保存 Bearer token。"""

    def __init__(self, base_url: Optional[str] = None, timeout: float = 30.0) -> None:
        self.base_url = (
            base_url
            or os.environ.get("API_BASE_URL")
            or DEFAULT_API_BASE_URL
        ).rstrip("/")
        self.timeout = timeout
        self.token: Optional[str] = None
        self.user: Optional[Dict[str, Any]] = None

    @property
    def is_logged_in(self) -> bool:
        """当前是否持有有效（未主动清除的）登录令牌。"""
        return bool(self.token)

    def logout_local(self) -> None:
        """仅清空本地内存中的登录状态。"""
        self.token = None
        self.user = None

    # ------------------------------------------------------------------
    # 底层请求与响应包装解析
    # ------------------------------------------------------------------
    def _build_headers(self, require_auth: bool, content_type: Optional[str] = None) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        if require_auth:
            if not self.token:
                raise APIError(2001, ERROR_MESSAGES[2001])
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    @staticmethod
    def _clean_params(params: Optional[Dict[str, Any]]) -> Optional[str]:
        """去掉值为 None 的查询参数并编码；布尔值转为小写字符串。"""
        if not params:
            return None
        cleaned: Dict[str, str] = {}
        for key, value in params.items():
            if value is None:
                continue
            if isinstance(value, bool):
                cleaned[key] = "true" if value else "false"
            else:
                cleaned[key] = str(value)
        if not cleaned:
            return None
        return urllib.parse.urlencode(cleaned)

    def _parse_response(self, raw: bytes, http_status: int) -> Any:
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            if 200 <= http_status < 300:
                return {}
            raise APIError(5000, f"服务器返回空响应（HTTP {http_status}）", http_status=http_status)
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            raise APIError(
                5000,
                f"服务器响应不是合法 JSON（HTTP {http_status}）：{text[:120]}",
                http_status=http_status,
            )
        if not isinstance(payload, dict) or "code" not in payload:
            raise APIError(5000, "服务器响应缺少统一包装字段 code", payload, http_status)
        code = payload.get("code")
        message = payload.get("message") or ""
        data = payload.get("data")
        if code != 0:
            try:
                code_int = int(code)
            except (TypeError, ValueError):
                code_int = 5000
            if code_int == 2001:
                # 令牌失效时清空本地会话，便于界面退回到登录菜单
                self.logout_local()
            raise APIError(
                code_int,
                message if message else ERROR_MESSAGES.get(code_int, "请求失败"),
                data,
                http_status,
            )
        return data

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        raw_body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        require_auth: bool = True,
    ) -> Any:
        url = self.base_url + path
        query = self._clean_params(params)
        if query:
            url = f"{url}?{query}"

        data = raw_body
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            content_type = "application/json; charset=utf-8"

        headers = self._build_headers(require_auth, content_type)
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read()
            except OSError:
                raw = b""
            return self._parse_response(raw, exc.code)
        except urllib.error.URLError as exc:
            raise APIError(
                5000,
                f"无法连接后端服务 {self.base_url}，请先启动后端（原因：{exc.reason}）",
            )
        except OSError as exc:
            raise APIError(5000, f"网络请求失败：{exc}")
        return self._parse_response(raw, status)

    @staticmethod
    def _build_multipart(file_path: str) -> tuple[str, bytes]:
        """读取本地文件并组装 multipart/form-data 的 file 字段。"""
        path = Path(file_path)
        if not path.is_file():
            raise APIError(4001, f"文件不存在或不是有效文件：{file_path}")
        suffix = path.suffix.lstrip(".").lower()
        if suffix not in IMPORT_FORMATS:
            suffix_text = f".{suffix}" if suffix else "无后缀"
            raise APIError(
                4001,
                f"文件格式不支持（当前为 {suffix_text}）：仅支持 .txt / .csv "
                f"格式的词典文件，且单文件不超过 {IMPORT_MAX_BYTES / 1024 / 1024:.0f}MB",
            )
        size = path.stat().st_size
        if size > IMPORT_MAX_BYTES:
            raise APIError(
                4001,
                f"文件超过 {IMPORT_MAX_BYTES / 1024 / 1024:.0f}MB 上限"
                f"（当前 {size / 1024 / 1024:.1f}MB），请拆分或压缩后再导入",
            )
        content = path.read_bytes()
        filename = path.name.replace('"', "").replace("\r", "").replace("\n", "")
        mime = "text/csv" if suffix == "csv" else "text/plain"
        boundary = "----ILOVEWordBoundary" + uuid.uuid4().hex
        parts = [
            f"--{boundary}\r\n".encode("ascii"),
            (
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                f"Content-Type: {mime}\r\n\r\n"
            ).encode("utf-8"),
            content,
            f"\r\n--{boundary}--\r\n".encode("ascii"),
        ]
        return boundary, b"".join(parts)

    # ------------------------------------------------------------------
    # 3.1 认证（4 个接口）
    # ------------------------------------------------------------------
    def register(self, username: str, password: str, nickname: Optional[str] = None) -> Any:
        """API 1：POST /api/auth/register 注册新用户。"""
        body: Dict[str, Any] = {"username": username, "password": password}
        if nickname is not None:
            body["nickname"] = nickname
        return self._request("POST", "/api/auth/register", body=body, require_auth=False)

    def login(self, username: str, password: str) -> Any:
        """API 2：POST /api/auth/login 登录并保存 token 与用户信息。"""
        data = self._request(
            "POST",
            "/api/auth/login",
            body={"username": username, "password": password},
            require_auth=False,
        )
        if isinstance(data, dict) and data.get("token"):
            self.token = data["token"]
            self.user = data.get("user")
        return data

    def logout(self) -> Any:
        """API 3：POST /api/auth/logout 退出登录并清空本地令牌。"""
        try:
            return self._request("POST", "/api/auth/logout")
        finally:
            self.logout_local()

    def get_me(self) -> Any:
        """API 4：GET /api/auth/me 查看当前用户信息。"""
        data = self._request("GET", "/api/auth/me")
        if isinstance(data, dict):
            self.user = data
        return data

    # ------------------------------------------------------------------
    # 3.2 词本（4 个接口）
    # ------------------------------------------------------------------
    def list_wordbooks(self) -> Any:
        """API 5：GET /api/wordbooks 词本列表。"""
        return self._request("GET", "/api/wordbooks")

    def create_wordbook(self, name: str, description: Optional[str] = None) -> Any:
        """API 6：POST /api/wordbooks 新建个人词本。"""
        body: Dict[str, Any] = {"name": name}
        if description is not None:
            body["description"] = description
        return self._request("POST", "/api/wordbooks", body=body)

    def update_wordbook(
        self,
        book_id: int,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Any:
        """API 7：PUT /api/wordbooks/{book_id} 修改词本名称或描述。"""
        body: Dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if description is not None:
            body["description"] = description
        return self._request("PUT", f"/api/wordbooks/{int(book_id)}", body=body)

    def delete_wordbook(self, book_id: int) -> Any:
        """API 8：DELETE /api/wordbooks/{book_id} 删除个人词本。"""
        return self._request("DELETE", f"/api/wordbooks/{int(book_id)}")

    # ------------------------------------------------------------------
    # 3.3 导入（2 个接口）
    # ------------------------------------------------------------------
    def import_words(self, book_id: int, file_path: str) -> Any:
        """API 9：POST /api/wordbooks/{book_id}/import 上传 TXT/CSV 词典文件。"""
        boundary, raw_body = self._build_multipart(file_path)
        return self._request(
            "POST",
            f"/api/wordbooks/{int(book_id)}/import",
            raw_body=raw_body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )

    def get_import_logs(
        self,
        wordbook_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Any:
        """API 10：GET /api/import/logs 导入日志分页查询。"""
        return self._request(
            "GET",
            "/api/import/logs",
            params={"wordbook_id": wordbook_id, "page": page, "page_size": page_size},
        )

    # ------------------------------------------------------------------
    # 3.4 单词查询（1 个接口）
    # ------------------------------------------------------------------
    def query_words(
        self,
        keyword: str,
        direction: str = "auto",
        wordbook_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Any:
        """API 11：GET /api/words/query 双向单词查询（词条含 meaning_hint）。"""
        return self._request(
            "GET",
            "/api/words/query",
            params={
                "keyword": keyword,
                "direction": direction,
                "wordbook_id": wordbook_id,
                "page": page,
                "page_size": page_size,
            },
        )

    # ------------------------------------------------------------------
    # 3.5 背单词（5 个接口）
    # ------------------------------------------------------------------
    def create_study_session(
        self,
        wordbook_id: int,
        question_type: Optional[int] = None,
        plan_id: Optional[int] = None,
        source_type: Optional[str] = None,
        count: int = 20,
        mnemonic_mode: bool = False,
    ) -> Any:
        """API 12：POST /api/study/sessions 创建背词会话（mnemonic_mode 默认关闭）。"""
        body: Dict[str, Any] = {
            "wordbook_id": int(wordbook_id),
            "count": int(count),
            "mnemonic_mode": bool(mnemonic_mode),
        }
        if question_type is not None:
            body["question_type"] = int(question_type)
        if plan_id is not None:
            body["plan_id"] = int(plan_id)
        if source_type is not None:
            body["source_type"] = source_type
        return self._request("POST", "/api/study/sessions", body=body)

    def get_next_question(self, session_id: int) -> Any:
        """API 13：GET /api/study/sessions/{session_id}/next 获取下一题（助记模式时 question.meaning_hint 非空）。"""
        return self._request("GET", f"/api/study/sessions/{int(session_id)}/next")

    def submit_answer(
        self,
        session_id: int,
        word_id: int,
        question_type: int,
        selected_keys: Sequence[str],
        duration_ms: int = 0,
    ) -> Any:
        """API 14：POST /api/study/sessions/{session_id}/answers 提交答案并判分（助记模式时反馈含 meaning_hint）。"""
        body = {
            "word_id": int(word_id),
            "question_type": int(question_type),
            "selected_keys": list(selected_keys),
            "duration_ms": int(duration_ms),
        }
        return self._request(
            "POST", f"/api/study/sessions/{int(session_id)}/answers", body=body
        )

    def finish_session(self, session_id: int) -> Any:
        """API 15：POST /api/study/sessions/{session_id}/finish 结束会话并生成报告。"""
        return self._request("POST", f"/api/study/sessions/{int(session_id)}/finish")

    def get_session_report(self, session_id: int) -> Any:
        """API 16：GET /api/study/sessions/{session_id}/report 查询单次报告。"""
        return self._request("GET", f"/api/study/sessions/{int(session_id)}/report")

    # ------------------------------------------------------------------
    # 3.6 学习效果报告（4 个接口）
    # ------------------------------------------------------------------
    def get_summary_report(
        self,
        wordbook_id: Optional[int] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Any:
        """API 17：GET /api/reports/summary 总体学习效果统计。"""
        return self._request(
            "GET",
            "/api/reports/summary",
            params={
                "wordbook_id": wordbook_id,
                "start_date": start_date,
                "end_date": end_date,
            },
        )

    def get_stats_report(
        self,
        granularity: str = "day",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        wordbook_id: Optional[int] = None,
    ) -> Any:
        """API 18：GET /api/reports/stats 按天/周/月统计。"""
        return self._request(
            "GET",
            "/api/reports/stats",
            params={
                "granularity": granularity,
                "start_date": start_date,
                "end_date": end_date,
                "wordbook_id": wordbook_id,
            },
        )

    def get_mastered_words(
        self,
        wordbook_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Any:
        """API 19：GET /api/reports/mastered 掌握清单（词条含 meaning_hint）。"""
        return self._request(
            "GET",
            "/api/reports/mastered",
            params={"wordbook_id": wordbook_id, "page": page, "page_size": page_size},
        )

    def get_word_report(self, word_id: int) -> Any:
        """API 20：GET /api/reports/word/{word_id} 单单词学习详情（含 meaning_hint）。"""
        return self._request("GET", f"/api/reports/word/{int(word_id)}")

    # ------------------------------------------------------------------
    # 3.7 进度与难度（3 个接口）
    # ------------------------------------------------------------------
    def list_progress(
        self,
        wordbook_id: Optional[int] = None,
        mastery_status: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Any:
        """API 21：GET /api/progress 学习进度分页列表（词条含 meaning_hint）。"""
        return self._request(
            "GET",
            "/api/progress",
            params={
                "wordbook_id": wordbook_id,
                "mastery_status": mastery_status,
                "page": page,
                "page_size": page_size,
            },
        )

    def update_word_difficulty(self, word_id: int, difficulty_level: int) -> Any:
        """API 22：PUT /api/progress/{word_id}/difficulty 手动调整单词难度。"""
        return self._request(
            "PUT",
            f"/api/progress/{int(word_id)}/difficulty",
            body={"difficulty_level": int(difficulty_level)},
        )

    def get_difficulty_distribution(self, wordbook_id: Optional[int] = None) -> Any:
        """API 23：GET /api/difficulty/distribution 难度分布。"""
        return self._request(
            "GET", "/api/difficulty/distribution", params={"wordbook_id": wordbook_id}
        )

    # ------------------------------------------------------------------
    # 3.8 复习（2 个接口）
    # ------------------------------------------------------------------
    def get_due_reviews(
        self,
        wordbook_id: Optional[int] = None,
        date: Optional[str] = None,
    ) -> Any:
        """API 24：GET /api/review/due 今日（或指定日期）到期复习词（词条含 meaning_hint）。"""
        return self._request(
            "GET", "/api/review/due", params={"wordbook_id": wordbook_id, "date": date}
        )

    def get_review_plan(self, wordbook_id: Optional[int] = None) -> Any:
        """API 25：GET /api/review/plan 复习周期计划分布。"""
        return self._request(
            "GET", "/api/review/plan", params={"wordbook_id": wordbook_id}
        )

    # ------------------------------------------------------------------
    # 3.9 每日计划（5 个接口）
    # ------------------------------------------------------------------
    def create_plan(
        self,
        wordbook_id: int,
        total_words: int,
        start_date: str,
        plan_days: int = PLAN_DEFAULT_DAYS,
        name: Optional[str] = None,
    ) -> Any:
        """API 26：POST /api/plans 新建每日背词计划。"""
        body: Dict[str, Any] = {
            "wordbook_id": int(wordbook_id),
            "total_words": int(total_words),
            "start_date": start_date,
            "plan_days": int(plan_days),
        }
        if name is not None:
            body["name"] = name
        return self._request("POST", "/api/plans", body=body)

    def list_plans(self, status: Optional[str] = None) -> Any:
        """API 27：GET /api/plans 计划列表。"""
        return self._request("GET", "/api/plans", params={"status": status})

    def update_plan(
        self,
        plan_id: int,
        status: Optional[str] = None,
        total_words: Optional[int] = None,
        start_date: Optional[str] = None,
        plan_days: Optional[int] = None,
        name: Optional[str] = None,
    ) -> Any:
        """API 28：PUT /api/plans/{plan_id} 修改计划状态或参数。"""
        body: Dict[str, Any] = {}
        if status is not None:
            body["status"] = status
        if total_words is not None:
            body["total_words"] = int(total_words)
        if start_date is not None:
            body["start_date"] = start_date
        if plan_days is not None:
            body["plan_days"] = int(plan_days)
        if name is not None:
            body["name"] = name
        return self._request("PUT", f"/api/plans/{int(plan_id)}", body=body)

    def delete_plan(self, plan_id: int) -> Any:
        """API 29：DELETE /api/plans/{plan_id} 删除计划。"""
        return self._request("DELETE", f"/api/plans/{int(plan_id)}")

    def get_plan_today(self, plan_id: int, date: Optional[str] = None) -> Any:
        """API 30：GET /api/plans/{plan_id}/today 查看计划今日任务（新词/复习词含 meaning_hint）。"""
        return self._request(
            "GET", f"/api/plans/{int(plan_id)}/today", params={"date": date}
        )


__all__ = [
    "APIClient",
    "APIError",
    "DEFAULT_API_BASE_URL",
    "QUESTION_TYPES",
    "QUESTION_OPTION_COUNT",
    "MASTERY_STATUS",
    "SOURCE_TYPES",
    "SOURCE_TYPE_LABELS",
    "PLAN_STATUSES",
    "PLAN_STATUS_LABELS",
    "REPORT_GRANULARITIES",
    "REPORT_GRANULARITY_LABELS",
    "QUERY_DIRECTIONS",
    "QUERY_DIRECTION_LABELS",
    "IMPORT_FORMATS",
    "DIFFICULTY_LETTER_MAX",
    "SCORE_BY_LEVEL",
    "MASTERY_STREAK_THRESHOLD",
    "REVIEW_INTERVALS_DAYS",
    "DYNAMIC_DIFFICULTY_WINDOW",
    "DIFFICULTY_UP_THRESHOLD",
    "DIFFICULTY_DOWN_THRESHOLD",
    "PLAN_DEFAULT_DAYS",
    "SESSION_TOKEN_TTL_DAYS",
    "IMPORT_MAX_BYTES",
    "ERROR_MESSAGES",
    "ERROR_HINTS",
]
