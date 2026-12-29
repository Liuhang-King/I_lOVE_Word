# -*- coding: utf-8 -*-
"""《我爱背单词》HTTP 服务层（仅 Python 标准库）。

路由完整覆盖 docs/00-契约.md 第 3 节全部 30 个 API，
统一响应包装 {"code": 0, "message": "ok", "data": ...}，
业务规则与数据访问直接复用 backend/services.py、auth.py、db.py。

启动方式：
    python -m backend.app
    python backend/app.py
"""

import json
import os
import re
import sys
import tempfile
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

# 兼容 `python -m backend.app` 与 `python backend/app.py` 两种启动方式
if __package__ in (None, ""):
    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from backend import auth, errors, services
    from backend.constants import (
        DEFAULT_DB_PATH,
        DEMO_PASSWORD,
        DEMO_USERNAME,
        ERR_FILE_FORMAT,
        ERR_PARAM,
        ERR_UNAUTHORIZED,
        IMPORT_MAX_BYTES,
        PLAN_STATUSES,
        QUERY_DIRECTIONS,
        REPORT_GRANULARITIES,
        SOURCE_TYPES,
    )
    from backend.db import init_app
    from backend.errors import ApiError
else:
    from . import auth, errors, services
    from .constants import (
        DEFAULT_DB_PATH,
        DEMO_PASSWORD,
        DEMO_USERNAME,
        ERR_FILE_FORMAT,
        ERR_PARAM,
        ERR_UNAUTHORIZED,
        IMPORT_MAX_BYTES,
        PLAN_STATUSES,
        QUERY_DIRECTIONS,
        REPORT_GRANULARITIES,
        SOURCE_TYPES,
    )
    from .db import init_app
    from .errors import ApiError

# 请求体上限：导入文件 10MB + multipart 边界与字段开销
MAX_REQUEST_BODY = IMPORT_MAX_BYTES + 1024 * 1024

_ROUTES = []


def route(method: str, pattern: str, auth_required: bool = True):
    """注册 HTTP 路由，路径参数统一用 [^/]+ 匹配后转整数校验。"""
    def decorator(func):
        _ROUTES.append((method, re.compile("^" + pattern + "$"), func, auth_required))
        return func
    return decorator


class RequestContext:
    """单次请求的解析上下文。"""

    def __init__(self, handler, db, user, token, params, query, body, raw_body, content_type):
        self.handler = handler
        self.db = db
        self.user = user
        self.users_id = user["users_id"] if user else None
        self.token = token
        self.params = params
        self.query = query
        self.body = body
        self.raw_body = raw_body
        self.content_type = content_type

    def query_one(self, key, default=None):
        values = self.query.get(key)
        return values[-1] if values else default

    def path_int(self, name, min_val=1):
        return services.parse_int(self.params.get(name), name, min_val=min_val)

    def query_int(self, name, default=None, min_val=None, max_val=None):
        value = self.query_one(name)
        if value is None or value == "":
            return default
        return services.parse_int(value, name, default=default, min_val=min_val, max_val=max_val)

    def query_date(self, name):
        return services.parse_date(self.query_one(name), name)

    def json_body(self, required=()):
        if not isinstance(self.body, dict):
            raise ApiError(ERR_PARAM, "请求体须为 JSON 对象")
        for key in required:
            if key not in self.body or self.body[key] is None or self.body[key] == "":
                raise ApiError(ERR_PARAM, "缺少必填参数 %s" % key)
        return self.body


def _choice(value, allowed, name, default=None):
    """校验枚举参数，非法值返回 1001。"""
    if value is None or value == "":
        return default
    if value not in allowed:
        raise ApiError(ERR_PARAM, "%s 须为 %s" % (name, "/".join(allowed)))
    return value


def _decode_header_param(value):
    """email.message.get_param 对 RFC2231 文件名返回 (charset, lang, text)。"""
    if isinstance(value, tuple):
        charset, _, text = value
        try:
            return text.encode("latin-1").decode(charset or "utf-8")
        except (UnicodeError, LookupError):
            return text
    return value


def parse_multipart_file(body: bytes, content_type: str, field_name: str = "file"):
    """手写二进制安全的 multipart/form-data 解析，返回 (字段名, 文件名, 字节内容)。"""
    match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type or "", re.IGNORECASE)
    if not match:
        raise ApiError(ERR_PARAM, "multipart/form-data 缺少 boundary")
    boundary = (match.group(1) or match.group(2)).encode("latin-1")
    delimiter = b"--" + boundary

    for part in body.split(delimiter)[1:]:
        if part.startswith(b"--"):
            break  # 结束边界
        if part.startswith(b"\r\n"):
            part = part[2:]
        elif part.startswith(b"\n"):
            part = part[1:]
        sep = part.find(b"\r\n\r\n")
        if sep >= 0:
            head_sep, tail = 4, b"\r\n"
        else:
            sep = part.find(b"\n\n")
            head_sep, tail = 2, b"\n"
        if sep < 0:
            continue
        header_bytes = part[:sep]
        content = part[sep + head_sep:]
        if content.endswith(tail):
            content = content[:-len(tail)]  # 仅去除紧邻下一 boundary 的换行

        from email.message import Message
        disp_line = ""
        for line in header_bytes.decode("utf-8", "replace").replace("\r\n", "\n").split("\n"):
            if line.lower().startswith("content-disposition:"):
                disp_line = line.split(":", 1)[1].strip()
                break
        if not disp_line:
            continue
        msg = Message()
        msg["Content-Disposition"] = disp_line
        name = _decode_header_param(msg.get_param("name", header="content-disposition"))
        if name != field_name:
            continue
        filename = _decode_header_param(msg.get_param("filename", header="content-disposition"))
        filename = os.path.basename(str(filename or "").replace("\\", "/")).strip()
        return name, filename, content
    raise ApiError(ERR_PARAM, "multipart/form-data 中缺少 file 字段")


def _query_progress(db, users_id, wordbooks_id=None, mastery_status=None, page=1, page_size=20):
    """GET /api/progress 只读列表查询（含未学习词，带 users_id 隔离）。"""
    p, s = services.parse_pagination(page, page_size)
    status = services.parse_int(mastery_status, "mastery_status", min_val=0, max_val=2)
    where = [services.wordbook_scope_sql("b")]
    params = [users_id, users_id]  # LEFT JOIN 的 users_id + 词本可见性的 users_id
    if wordbooks_id is not None:
        bid = services.parse_int(wordbooks_id, "wordbooks_id", min_val=1)
        services.accessible_wordbook(db, users_id, bid)
        where.append("w.wordbooks_id = ?")
        params.append(bid)
    if status is not None:
        where.append("COALESCE(p.mastery_status, 0) = ?")
        params.append(status)
    clause = " AND ".join(where)
    where.append("w.is_deleted = 0 AND b.is_deleted = 0")
    from_sql = (
        "FROM words w JOIN wordbooks b ON b.id = w.wordbooks_id "
        "LEFT JOIN user_word_progress p ON p.is_deleted = 0 AND p.words_id = w.id AND p.users_id = ? "
        "WHERE %s" % " AND ".join(where)
    )
    total = db.fetchone("SELECT COUNT(*) AS c %s" % from_sql, params)["c"]
    rows = db.fetchall(
        """
        SELECT w.id AS words_id, w.word, w.meaning_hint,
               COALESCE(p.mastery_status, 0) AS mastery_status,
               COALESCE(p.streak_correct, 0) AS streak_correct,
               COALESCE(p.difficulty_level, w.difficulty_level) AS difficulty_level,
               COALESCE(p.total_attempts, 0) AS total_attempts,
               COALESCE(p.correct_count, 0) AS correct_count,
               COALESCE(p.accuracy_rate, 0.0) AS accuracy_rate,
               COALESCE(p.review_step, 0) AS review_step,
               p.next_review_date
        %s
        ORDER BY p.updated_at DESC, w.id ASC LIMIT ? OFFSET ?
        """ % from_sql,
        params + [s, (p - 1) * s],
    )
    services.attach_translations(db, rows)
    items = [{
        "words_id": r["words_id"],
        "word": r["word"],
        "translations": services.translations_of(r),
        "meaning_hint": r.get("meaning_hint", ""),
        "mastery_status": r["mastery_status"],
        "streak_correct": r["streak_correct"],
        "difficulty_level": r["difficulty_level"],
        "total_attempts": r["total_attempts"],
        "correct_count": r["correct_count"],
        "accuracy_rate": r["accuracy_rate"],
        "review_step": r["review_step"],
        "next_review_date": r["next_review_date"],
    } for r in rows]
    return {"total": total, "page": p, "page_size": s, "items": items}


# ---------------------------------------------------------------------------
# 3.1 认证（4）
# ---------------------------------------------------------------------------

@route("POST", r"/api/auth/register", auth_required=False)
def api_register(ctx):
    body = ctx.json_body(required=("username", "password"))
    return auth.register_user(ctx.db, body["username"], body["password"], body.get("nickname", ""))


@route("POST", r"/api/auth/login", auth_required=False)
def api_login(ctx):
    body = ctx.json_body(required=("username", "password"))
    return auth.login_user(ctx.db, body["username"], body["password"])


@route("POST", r"/api/auth/logout")
def api_logout(ctx):
    auth.logout_user(ctx.db, ctx.token)
    return {}


@route("GET", r"/api/auth/me")
def api_me(ctx):
    return {
        "users_id": ctx.users_id,
        "username": ctx.user.get("username"),
        "nickname": ctx.user.get("nickname"),
        "created_at": ctx.user.get("created_at"),
        "last_login_at": ctx.user.get("last_login_at"),
    }


# ---------------------------------------------------------------------------
# 3.2 词本（4）
# ---------------------------------------------------------------------------

@route("GET", r"/api/wordbooks")
def api_list_wordbooks(ctx):
    return services.list_wordbooks(ctx.db, ctx.users_id)


@route("POST", r"/api/wordbooks")
def api_create_wordbook(ctx):
    body = ctx.json_body(required=("name",))
    return services.create_wordbook(ctx.db, ctx.users_id, body["name"], body.get("description", ""))


@route("PUT", r"/api/wordbooks/(?P<book_id>[^/]+)")
def api_update_wordbook(ctx):
    body = ctx.json_body()
    book_id = ctx.path_int("book_id")
    kwargs = {}
    if "name" in body:
        kwargs["name"] = body["name"]
    if "description" in body:
        kwargs["description"] = body["description"]
    return services.update_wordbook(ctx.db, ctx.users_id, book_id, **kwargs)


@route("DELETE", r"/api/wordbooks/(?P<book_id>[^/]+)")
def api_delete_wordbook(ctx):
    book_id = ctx.path_int("book_id")
    services.delete_wordbook(ctx.db, ctx.users_id, book_id)
    return {"deleted": True}


# ---------------------------------------------------------------------------
# 3.3 导入（2）
# ---------------------------------------------------------------------------

@route("POST", r"/api/wordbooks/(?P<book_id>[^/]+)/import")
def api_import_dictionary(ctx):
    book_id = ctx.path_int("book_id")
    _, file_name, content = parse_multipart_file(ctx.raw_body, ctx.content_type, "file")
    ext = os.path.splitext(file_name)[1].lower().lstrip(".")
    if ext not in ("txt", "csv"):
        raise ApiError(ERR_FILE_FORMAT, "仅支持 .txt 与 .csv 词典文件")
    if len(content) > IMPORT_MAX_BYTES:
        raise ApiError(ERR_FILE_FORMAT, "文件大小不能超过 10MB")
    fd, tmp_path = tempfile.mkstemp(prefix="word_dict_", suffix="." + ext)
    try:
        with os.fdopen(fd, "wb") as fp:
            fp.write(content)
        return services.import_dictionary(ctx.db, ctx.users_id, book_id, tmp_path, file_name)
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


@route("GET", r"/api/import/logs")
def api_import_logs(ctx):
    wordbooks_id = ctx.query_int("wordbooks_id", min_val=1)
    page, page_size = services.parse_pagination(ctx.query_one("page"), ctx.query_one("page_size"))
    return services.get_import_logs(ctx.db, ctx.users_id, wordbooks_id, page, page_size)


# ---------------------------------------------------------------------------
# 3.4 单词查询（1）
# ---------------------------------------------------------------------------

@route("GET", r"/api/words/query")
def api_query_words(ctx):
    keyword = ctx.query_one("keyword")
    if not keyword:
        raise ApiError(ERR_PARAM, "查询关键词 keyword 不能为空")
    direction = _choice(ctx.query_one("direction"), QUERY_DIRECTIONS, "direction", "auto")
    wordbooks_id = ctx.query_int("wordbooks_id", min_val=1)
    page, page_size = services.parse_pagination(ctx.query_one("page"), ctx.query_one("page_size"))
    return services.query_word(ctx.db, ctx.users_id, keyword, direction, wordbooks_id, page, page_size)


# ---------------------------------------------------------------------------
# 3.5 背单词（5）
# ---------------------------------------------------------------------------

@route("POST", r"/api/study/sessions")
def api_start_session(ctx):
    body = ctx.json_body(required=("wordbooks_id",))
    wordbooks_id = services.parse_int(body.get("wordbooks_id"), "wordbooks_id", min_val=1)
    question_type = services.parse_int(body.get("question_type"), "question_type", 0, 0, 4)
    study_plans_id = services.parse_int(body.get("study_plans_id"), "study_plans_id", min_val=1)
    source_type = _choice(body.get("source_type") or "plan", SOURCE_TYPES, "source_type", "plan")
    count = services.parse_int(body.get("count"), "count", 20, 1, 200)
    return services.start_study_session(
        ctx.db, ctx.users_id, wordbooks_id, question_type, study_plans_id, source_type, count,
        mnemonic_mode=bool(body.get("mnemonic_mode", False)),
    )


@route("GET", r"/api/study/sessions/(?P<study_sessions_id>[^/]+)/next")
def api_next_question(ctx):
    study_sessions_id = ctx.path_int("study_sessions_id")
    question = services.generate_question(ctx.db, ctx.users_id, study_sessions_id)
    return {"finished": question is None, "question": question}


@route("POST", r"/api/study/sessions/(?P<study_sessions_id>[^/]+)/answers")
def api_submit_answer(ctx):
    body = ctx.json_body(required=("words_id", "question_type", "selected_keys"))
    study_sessions_id = ctx.path_int("study_sessions_id")
    words_id = services.parse_int(body.get("words_id"), "words_id", min_val=1)
    question_type = services.parse_int(body.get("question_type"), "question_type", min_val=1, max_val=4)
    if not isinstance(body.get("selected_keys"), list):
        raise ApiError(ERR_PARAM, "selected_keys 须为数组")
    duration_ms = services.parse_int(body.get("duration_ms"), "duration_ms", 0, min_val=0)
    return services.submit_answer(
        ctx.db, ctx.users_id, study_sessions_id, words_id, question_type, body["selected_keys"], duration_ms
    )


@route("POST", r"/api/study/sessions/(?P<study_sessions_id>[^/]+)/finish")
def api_finish_session(ctx):
    return services.finish_study_session(ctx.db, ctx.users_id, ctx.path_int("study_sessions_id"))


@route("GET", r"/api/study/sessions/(?P<study_sessions_id>[^/]+)/report")
def api_session_report(ctx):
    return services.get_session_report(ctx.db, ctx.users_id, ctx.path_int("study_sessions_id"))


# ---------------------------------------------------------------------------
# 3.6 学习效果报告（4）
# ---------------------------------------------------------------------------

@route("GET", r"/api/reports/summary")
def api_reports_summary(ctx):
    return services.get_reports_summary(
        ctx.db, ctx.users_id,
        wordbooks_id=ctx.query_int("wordbooks_id", min_val=1),
        start_date=ctx.query_date("start_date"),
        end_date=ctx.query_date("end_date"),
    )


@route("GET", r"/api/reports/stats")
def api_reports_stats(ctx):
    granularity = _choice(ctx.query_one("granularity"), REPORT_GRANULARITIES, "granularity", "day")
    return services.generate_study_report(
        ctx.db, ctx.users_id,
        granularity=granularity,
        start_date=ctx.query_date("start_date"),
        end_date=ctx.query_date("end_date"),
        wordbooks_id=ctx.query_int("wordbooks_id", min_val=1),
    )


@route("GET", r"/api/reports/mastered")
def api_reports_mastered(ctx):
    page, page_size = services.parse_pagination(ctx.query_one("page"), ctx.query_one("page_size"))
    return services.query_mastered_list(
        ctx.db, ctx.users_id, ctx.query_int("wordbooks_id", min_val=1), page, page_size
    )


@route("GET", r"/api/reports/word/(?P<words_id>[^/]+)")
def api_reports_word_detail(ctx):
    return services.query_word_detail(ctx.db, ctx.users_id, ctx.path_int("words_id"))


# ---------------------------------------------------------------------------
# 3.7 进度与难度（3）
# ---------------------------------------------------------------------------

@route("GET", r"/api/progress")
def api_progress(ctx):
    page, page_size = services.parse_pagination(ctx.query_one("page"), ctx.query_one("page_size"))
    return _query_progress(
        ctx.db, ctx.users_id,
        wordbooks_id=ctx.query_int("wordbooks_id", min_val=1),
        mastery_status=ctx.query_int("mastery_status", min_val=0, max_val=2),
        page=page, page_size=page_size,
    )


@route("PUT", r"/api/progress/(?P<words_id>[^/]+)/difficulty")
def api_set_difficulty(ctx):
    body = ctx.json_body(required=("difficulty_level",))
    words_id = ctx.path_int("words_id")
    level = services.parse_int(body.get("difficulty_level"), "difficulty_level", min_val=1, max_val=5)
    return services.set_word_difficulty(ctx.db, ctx.users_id, words_id, level)


@route("GET", r"/api/difficulty/distribution")
def api_difficulty_distribution(ctx):
    return services.get_difficulty_distribution(
        ctx.db, ctx.users_id, ctx.query_int("wordbooks_id", min_val=1)
    )


# ---------------------------------------------------------------------------
# 3.8 复习（2）
# ---------------------------------------------------------------------------

@route("GET", r"/api/review/due")
def api_review_due(ctx):
    return services.get_due_words(
        ctx.db, ctx.users_id,
        wordbooks_id=ctx.query_int("wordbooks_id", min_val=1),
        due_date=ctx.query_date("date"),
    )


@route("GET", r"/api/review/plan")
def api_review_plan(ctx):
    return services.get_review_plan_overview(
        ctx.db, ctx.users_id, ctx.query_int("wordbooks_id", min_val=1)
    )


# ---------------------------------------------------------------------------
# 3.9 每日计划（5）
# ---------------------------------------------------------------------------

@route("POST", r"/api/plans")
def api_create_plan(ctx):
    body = ctx.json_body(required=("wordbooks_id", "total_words", "start_date"))
    return services.create_study_plan(
        ctx.db, ctx.users_id,
        wordbooks_id=services.parse_int(body.get("wordbooks_id"), "wordbooks_id", min_val=1),
        total_words=services.parse_int(body.get("total_words"), "total_words", min_val=1),
        start_date=services.parse_date(body.get("start_date"), "start_date"),
        plan_days=services.parse_int(body.get("plan_days"), "plan_days", 30, min_val=1),
        name=body.get("name"),
    )


@route("GET", r"/api/plans")
def api_list_plans(ctx):
    status = _choice(ctx.query_one("status"), PLAN_STATUSES, "status")
    return services.list_study_plans(ctx.db, ctx.users_id, status)


@route("PUT", r"/api/plans/(?P<study_plans_id>[^/]+)")
def api_update_plan(ctx):
    body = ctx.json_body()
    study_plans_id = ctx.path_int("study_plans_id")
    allowed = ("status", "total_words", "start_date", "plan_days", "name")
    kwargs = {k: body[k] for k in allowed if k in body}
    return services.update_study_plan(ctx.db, ctx.users_id, study_plans_id, **kwargs)


@route("DELETE", r"/api/plans/(?P<study_plans_id>[^/]+)")
def api_delete_plan(ctx):
    services.delete_study_plan(ctx.db, ctx.users_id, ctx.path_int("study_plans_id"))
    return {"deleted": True}


@route("GET", r"/api/plans/(?P<study_plans_id>[^/]+)/today")
def api_plan_today(ctx):
    return services.get_today_tasks(
        ctx.db, ctx.users_id, ctx.path_int("study_plans_id"), target_date=ctx.query_date("date")
    )


@route("GET", r"/api/audit/deleted")
def api_audit_deleted(ctx):
    table = ctx.query_one("table") or "wordbooks"
    limit = ctx.query_int("limit", min_val=1, max_val=200)
    return services.list_deleted_audit(ctx.db, ctx.users_id, table, limit or 50)


@route("POST", r"/api/audit/restore")
def api_audit_restore(ctx):
    body = ctx.json_body(required=("table", "id"))
    row_id = services.parse_int(body.get("id"), "id", min_val=1)
    return services.restore_deleted_record(ctx.db, ctx.users_id, str(body["table"]).strip(), row_id)


class AppHandler(BaseHTTPRequestHandler):
    """将 HTTP 请求分发到已注册的 API 函数。"""

    protocol_version = "HTTP/1.1"
    server_version = "I Love Words/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[HTTP] %s - %s\n" % (self.address_string(), fmt % args))

    def _write_json(self, status: int, payload: dict):
        raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self, method: str):
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            raise ApiError(ERR_PARAM, "Content-Length 非法")
        if length < 0:
            raise ApiError(ERR_PARAM, "Content-Length 非法")
        if length > MAX_REQUEST_BODY:
            raise ApiError(ERR_FILE_FORMAT, "上传内容超过 10MB 限制")
        raw = self.rfile.read(length) if length else b""
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" in content_type.lower():
            return raw, content_type, None
        if not raw:
            return raw, content_type, {}
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(ERR_PARAM, "请求体不是合法 JSON")
        if not isinstance(body, dict):
            raise ApiError(ERR_PARAM, "请求体须为 JSON 对象")
        return raw, content_type, body

    def _dispatch(self, method: str):
        try:
            split = urlsplit(self.path)
            path = split.path.rstrip("/") or "/"
            query = parse_qs(split.query, keep_blank_values=True)
            matched = None
            params = {}
            for http_method, pattern, func, need_auth in _ROUTES:
                if http_method != method:
                    continue
                m = pattern.match(path)
                if m:
                    matched = (func, need_auth)
                    params = m.groupdict()
                    break
            if matched is None:
                raise ApiError(404, "接口不存在：%s %s" % (method, path), http_status=404)

            func, need_auth = matched
            token = None
            user = None
            if need_auth:
                header = self.headers.get("Authorization", "").strip()
                parts = header.split(None, 1)
                if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
                    raise ApiError(ERR_UNAUTHORIZED, "缺少 Bearer token，请先登录")
                token = parts[1].strip()
                user = auth.require_auth(self.server.db, token)

            raw, content_type, body = self._read_body(method)
            ctx = RequestContext(
                self, self.server.db, user,
                token, params, query, body, raw, content_type,
            )
            self._write_json(200, {"code": 0, "message": "ok", "data": func(ctx)})
        except ApiError as exc:
            self._write_json(exc.http_status, exc.to_response())
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            traceback.print_exc()
            err = errors.internal_error(exc)
            self._write_json(err.http_status, err.to_response())

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")


class AppServer(ThreadingHTTPServer):
    """携带数据库连接的多线程 HTTP 服务。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, db: "init_app", handler_class=AppHandler):
        self.db = db
        super().__init__(server_address, handler_class)


def create_server(db_path=None, host: str = "127.0.0.1", port=None) -> AppServer:
    """初始化数据库并返回 HTTP 服务器实例（未开始监听）。"""
    db = init_app(db_path)
    resolved_port = int(port if port is not None else os.environ.get("PORT", "8000"))
    return AppServer((host, resolved_port), db)


def main():
    """命令行入口：启动服务并等待 Ctrl+C 优雅退出。"""
    db_path = os.environ.get("WORD_DB", DEFAULT_DB_PATH)
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "127.0.0.1")
    server = create_server(db_path, host=host, port=port)
    print("=" * 60)
    print("《我爱背单词》后端服务已启动")
    print("监听地址：http://%s:%d" % (host, server.server_address[1]))
    print("数据库：%s" % db_path)
    print("演示账号：%s / %s" % (DEMO_USERNAME, DEMO_PASSWORD))
    print("按 Ctrl+C 优雅退出")
    print("=" * 60)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭服务...")
    finally:
        server.server_close()
        server.db.close()
        print("服务已退出")


if __name__ == "__main__":
    main()
