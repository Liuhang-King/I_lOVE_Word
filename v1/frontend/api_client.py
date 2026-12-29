# -*- coding: utf-8 -*-
"""《我爱背单词》v1 P0 初版 REST API 客户端（仅使用 Python 标准库）。

依据 v1/docs/00-P0契约.md 第 3 节实现全部 19 个接口，按第 5 节集中定义枚举与算法常量。
统一解析 {"code", "message", "data"} 响应包装；非 0 时抛出 APIError 并给出中文提示。
登录成功后在内存中保存 token，后续请求自动附加 Authorization: Bearer <token>。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

# ---------------------------------------------------------------------------
# 服务地址与契约第 5 节常量
# ---------------------------------------------------------------------------
DEFAULT_API_BASE_URL = "http://127.0.0.1:8050"

QUESTION_TYPES = {
    1: "根据中文意思选择合适的单词（单选英文）",
    2: "根据中文意思多项选择单词（多选英文）",
    3: "根据英文选择合适的中文意思（单选中文）",
    4: "根据英文多项选择合适的中文意思（多选中文）",
}
QUESTION_OPTION_COUNT = {"single": 4, "multi_min": 4, "multi_max": 6}
MASTERY_STATUS = {0: "未学习", 1: "复习中", 2: "已掌握"}
QUERY_DIRECTIONS = ("auto", "en2zh", "zh2en")
QUERY_DIRECTION_LABELS = {
    "auto": "自动识别",
    "en2zh": "英文查中文",
    "zh2en": "中文查英文",
}
IMPORT_FORMATS = ("txt", "csv")
DIFFICULTY_LETTER_MAX = {1: 4, 2: 6, 3: 8, 4: 10, 5: 999}
SCORE_BY_LEVEL = {1: 10, 2: 20, 3: 30, 4: 40, 5: 50}
MASTERY_STREAK_THRESHOLD = 3
SESSION_TOKEN_TTL_DAYS = 7
IMPORT_MAX_BYTES = 10 * 1024 * 1024

# 契约第 1 节错误码对应的中文提示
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

# 边界场景的中文补充提示（菜单层展示）
ERROR_HINTS = {
    4001: (
        "上传要求：仅支持 .txt / .csv 格式的词典文件，单文件不超过 "
        f"{IMPORT_MAX_BYTES // 1024 // 1024}MB；请检查文件后缀、大小、"
        "编码（UTF-8/GBK）与内容格式后重试。"
    ),
    2002: (
        "公共词本只读，不能导入词条；请先新建个人词本，再向个人词本导入。"
    ),
    2001: "本地令牌已清除，即将返回未登录菜单，请重新登录后再继续。",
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
    """v1 P0 接口客户端，覆盖契约第 3 节 #1~#19。"""

    def __init__(self, base_url: Optional[str] = None, timeout: float = 30.0) -> None:
        self.base_url = (
            base_url or os.environ.get("API_BASE_URL") or DEFAULT_API_BASE_URL
        ).rstrip("/")
        self.timeout = timeout
        self.token: Optional[str] = None
        self.user: Optional[Dict[str, Any]] = None

    @property
    def is_logged_in(self) -> bool:
        """当前是否持有本地登录令牌。"""
        return bool(self.token)

    def logout_local(self) -> None:
        """仅清空本地内存中的登录状态。"""
        self.token = None
        self.user = None

    # ------------------------------------------------------------------
    # 底层请求、响应解析与 multipart 组装
    # ------------------------------------------------------------------
    def _build_headers(
        self, require_auth: bool, content_type: Optional[str] = None
    ) -> Dict[str, str]:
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
        """去掉 None 参数并对查询串编码。"""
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
        return urllib.parse.urlencode(cleaned) if cleaned else None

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
                # 令牌失效时清除本地会话，使界面退回未登录菜单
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
        """读取本地文件并组装 multipart/form-data 的 file 字段；本地校验后缀与 10MB 上限。"""
        path = Path(file_path)
        if not path.is_file():
            raise APIError(4001, f"文件不存在或不是有效文件：{file_path}")
        suffix = path.suffix.lstrip(".").lower()
        if suffix not in IMPORT_FORMATS:
            suffix_text = f".{suffix}" if suffix else "无后缀"
            raise APIError(
                4001,
                f"文件格式不支持（当前为 {suffix_text}）：仅支持 .txt / .csv "
                f"格式的词典文件，且单文件不超过 {IMPORT_MAX_BYTES // 1024 // 1024}MB",
            )
        size = path.stat().st_size
        if size > IMPORT_MAX_BYTES:
            raise APIError(
                4001,
                f"文件超过 {IMPORT_MAX_BYTES // 1024 // 1024}MB 上限"
                f"（当前 {size / 1024 / 1024:.1f}MB），请拆分或压缩后再导入",
            )
        content = path.read_bytes()
        filename = path.name.replace('"', "").replace("\r", "").replace("\n", "")
        mime = "text/csv" if suffix == "csv" else "text/plain"
        boundary = "----ILOVEWordV1Boundary" + uuid.uuid4().hex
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
    # 3.1 认证（#1~#4）
    # ------------------------------------------------------------------
    def register(
        self, username: str, password: str, nickname: Optional[str] = None
    ) -> Any:
        """#1 POST /api/auth/register。"""
        body: Dict[str, Any] = {"username": username, "password": password}
        if nickname is not None:
            body["nickname"] = nickname
        return self._request("POST", "/api/auth/register", body=body, require_auth=False)

    def login(self, username: str, password: str) -> Any:
        """#2 POST /api/auth/login，登录成功后在内存中保存 token。"""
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
        """#3 POST /api/auth/logout，并清空本地 token。"""
        try:
            return self._request("POST", "/api/auth/logout")
        finally:
            self.logout_local()

    def get_me(self) -> Any:
        """#4 GET /api/auth/me。"""
        data = self._request("GET", "/api/auth/me")
        if isinstance(data, dict):
            self.user = data
        return data

    # ------------------------------------------------------------------
    # 3.2 词本（#5~#6）
    # ------------------------------------------------------------------
    def list_wordbooks(self) -> Any:
        """#5 GET /api/wordbooks。"""
        return self._request("GET", "/api/wordbooks")

    def create_wordbook(self, name: str, description: Optional[str] = None) -> Any:
        """#6 POST /api/wordbooks。"""
        body: Dict[str, Any] = {"name": name}
        if description is not None:
            body["description"] = description
        return self._request("POST", "/api/wordbooks", body=body)

    # ------------------------------------------------------------------
    # 3.3 导入（#7~#8）
    # ------------------------------------------------------------------
    def import_words(self, book_id: int, file_path: str) -> Any:
        """#7 POST /api/wordbooks/{book_id}/import，multipart/form-data 上传 file 字段。"""
        boundary, raw_body = self._build_multipart(file_path)
        return self._request(
            "POST",
            f"/api/wordbooks/{int(book_id)}/import",
            raw_body=raw_body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )

    def get_import_logs(self, page: int = 1, page_size: int = 20) -> Any:
        """#8 GET /api/import/logs?page=&page_size=。"""
        return self._request(
            "GET", "/api/import/logs", params={"page": int(page), "page_size": int(page_size)}
        )

    # ------------------------------------------------------------------
    # 3.4 单词查询（#9）
    # ------------------------------------------------------------------
    def query_words(
        self,
        keyword: str,
        direction: str = "auto",
        wordbooks_id: Optional[int] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Any:
        """#9 GET /api/words/query。"""
        return self._request(
            "GET",
            "/api/words/query",
            params={
                "keyword": keyword,
                "direction": direction,
                "wordbooks_id": wordbooks_id,
                "page": int(page),
                "page_size": int(page_size),
            },
        )

    # ------------------------------------------------------------------
    # 3.5 背单词（#10~#14）
    # ------------------------------------------------------------------
    def create_study_session(
        self, wordbooks_id: int, question_type: int, count: int,
        mnemonic_mode: bool = False, word_ids: Optional[list[int]] = None,
    ) -> Any:
        """#10 POST /api/study/sessions（mnemonic_mode 默认关闭；word_ids 定向复习）。"""
        body: Dict[str, Any] = {
            "wordbooks_id": int(wordbooks_id),
            "question_type": int(question_type),
            "count": int(count),
            "mnemonic_mode": bool(mnemonic_mode),
        }
        if word_ids:
            body["word_ids"] = [int(w) for w in word_ids]
        return self._request("POST", "/api/study/sessions", body=body)

    def get_next_question(self, study_sessions_id: int) -> Any:
        """#11 GET /api/study/sessions/{study_sessions_id}/next。"""
        return self._request("GET", f"/api/study/sessions/{int(study_sessions_id)}/next")

    def submit_answer(
        self,
        study_sessions_id: int,
        question_id: str,
        answer: list[str],
        duration_ms: Optional[int] = None,
    ) -> Any:
        """#12 POST /api/study/sessions/{study_sessions_id}/answers。"""
        body: Dict[str, Any] = {"question_id": question_id, "answer": list(answer)}
        if duration_ms is not None:
            body["duration_ms"] = int(duration_ms)
        return self._request(
            "POST", f"/api/study/sessions/{int(study_sessions_id)}/answers", body=body
        )

    def finish_session(self, study_sessions_id: int) -> Any:
        """#13 POST /api/study/sessions/{study_sessions_id}/finish。"""
        return self._request("POST", f"/api/study/sessions/{int(study_sessions_id)}/finish")

    def get_session_report(self, study_sessions_id: int) -> Any:
        """#14 GET /api/study/sessions/{study_sessions_id}/report。"""
        return self._request("GET", f"/api/study/sessions/{int(study_sessions_id)}/report")

    # ------------------------------------------------------------------
    # 3.6 记忆记录与连词成句（#15~#17）
    # ------------------------------------------------------------------
    def get_memory_words(
        self, wordbooks_id: Optional[int] = None,
        study_date: Optional[str] = None, limit: int = 500,
    ) -> Any:
        """#15 GET /api/memory/words。"""
        params: Dict[str, Any] = {"limit": int(limit)}
        if wordbooks_id is not None:
            params["wordbooks_id"] = int(wordbooks_id)
        if study_date:
            params["date"] = study_date
        return self._request("GET", "/api/memory/words", params=params)

    def get_sentence_practice(
        self, wordbooks_id: Optional[int] = None, count: int = 10,
        seed: Optional[str] = None,
    ) -> Any:
        """#16 GET /api/sentence/practice。"""
        params: Dict[str, Any] = {"count": int(count)}
        if wordbooks_id is not None:
            params["wordbooks_id"] = int(wordbooks_id)
        if seed is not None:
            params["seed"] = seed
        return self._request("GET", "/api/sentence/practice", params=params)

    def record_sentence_study(
        self, words_id: int, is_correct: bool,
        user_answer: str = "", answer: str = "",
    ) -> Any:
        """#17 POST /api/sentence/records（提交即记目标词）。"""
        return self._request(
            "POST",
            "/api/sentence/records",
            body={
                "words_id": int(words_id),
                "is_correct": bool(is_correct),
                "user_answer": user_answer,
                "answer": answer,
            },
        )

    # ------------------------------------------------------------------
    # 3.7 软删除审计与恢复（#18~#19）
    # ------------------------------------------------------------------
    AUDIT_TABLES = (
        "users", "wordbooks", "words", "word_translations",
        "user_word_progress", "study_sessions", "study_records", "import_logs",
    )

    def list_deleted_audit(self, table: str = "wordbooks", limit: int = 50) -> Any:
        """#18 GET /api/audit/deleted。"""
        return self._request(
            "GET", "/api/audit/deleted",
            params={"table": table, "limit": int(limit)},
        )

    def restore_deleted(self, table: str, row_id: int) -> Any:
        """#19 POST /api/audit/restore。"""
        return self._request(
            "POST", "/api/audit/restore",
            body={"table": table, "id": int(row_id)},
        )
