# -*- coding: utf-8 -*-
"""《我爱背单词》v1 P0 HTTP 服务层（仅 Python 标准库）。

路由完整覆盖 v1/docs/00-P0契约.md 第 3 节全部 19 个 API，
统一响应包装 {"code": 0, "message": "ok", "data": ...}。

启动方式：
    python -m v1.backend.app
    python v1/backend/app.py
"""

import json
import os
import re
import sys
import tempfile
import traceback
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

# 兼容 `python -m v1.backend.app` 与 `python v1/backend/app.py` 两种启动方式
if __package__ in (None, ""):
    _ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from v1.backend import auth, errors, services
    from v1.backend.constants import (
        DEFAULT_DB_PATH,
        DEMO_PASSWORD,
        DEMO_USERNAME,
        ERR_FILE_FORMAT,
        ERR_FORBIDDEN,
        ERR_PARAM,
        ERR_UNAUTHORIZED,
        IMPORT_MAX_BYTES,
        QUERY_DIRECTIONS,
    )
    from v1.backend.db import init_app
    from v1.backend.errors import ApiError
else:
    from . import auth, errors, services
    from .constants import (
        DEFAULT_DB_PATH,
        DEMO_PASSWORD,
        DEMO_USERNAME,
        ERR_FILE_FORMAT,
        ERR_FORBIDDEN,
        ERR_PARAM,
        ERR_UNAUTHORIZED,
        IMPORT_MAX_BYTES,
        QUERY_DIRECTIONS,
    )
    from .db import init_app
    from .errors import ApiError

# 请求体上界：导入文件 10MB + multipart 边界与字段开销
MAX_REQUEST_BODY = IMPORT_MAX_BYTES + 1024 * 1024

# 同源静态资源根目录：v1/web
WEB_ROOT = (Path(__file__).resolve().parent.parent / "web").resolve()

# 允许托管的静态文件扩展名与 MIME 类型（文本类显式声明 charset=utf-8）
_STATIC_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}

# 所有响应统一兜底 CORS 响应头
_CORS_HEADERS = (
    ("Access-Control-Allow-Origin", "*"),
    ("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS"),
    ("Access-Control-Allow-Headers", "Content-Type, Authorization"),
)

_ROUTES = []


def route(method: str, pattern: str, auth_required: bool = True):
    """注册 HTTP 路由，路径参数统一用 [^/]+ 匹配后转整数校验。"""
    def decorator(func):
        _ROUTES.append((method, re.compile("^" + pattern + "$"), func, auth_required))
        return func
    return decorator


class RequestContext:
    """单次请求的解析上下文。"""

    def __init__(self, db, user, token, params, query, body, raw_body, content_type):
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
    """二进制安全的 multipart/form-data 解析，返回 (字段名, 文件名, 字节内容)。"""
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
    return None


@route("GET", r"/api/auth/me")
def api_me(ctx):
    return {
        "users_id": ctx.users_id,
        "username": ctx.user.get("username"),
        "nickname": ctx.user.get("nickname"),
    }


# ---------------------------------------------------------------------------
# 3.2 词本（2）
# ---------------------------------------------------------------------------

@route("GET", r"/api/wordbooks")
def api_list_wordbooks(ctx):
    return services.list_wordbooks(ctx.db, ctx.users_id)


@route("POST", r"/api/wordbooks")
def api_create_wordbook(ctx):
    body = ctx.json_body(required=("name",))
    if str(body.get("is_system", "0")).lower() in ("1", "true", "yes"):
        raise ApiError(ERR_FORBIDDEN, "系统公共词本为只读，不可创建或修改")
    return services.create_wordbook(ctx.db, ctx.users_id, body["name"], body.get("description", ""))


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
    fd, tmp_path = tempfile.mkstemp(prefix="v1_word_dict_", suffix="." + ext)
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
    page, page_size = services.parse_pagination(ctx.query_one("page"), ctx.query_one("page_size"))
    return services.get_import_logs(ctx.db, ctx.users_id, page, page_size)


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
    count = services.parse_int(body.get("count"), "count", 20, 1, 200)
    return services.start_study_session(
        ctx.db, ctx.users_id, wordbooks_id, question_type, count,
        mnemonic_mode=bool(body.get("mnemonic_mode", False)),
        word_ids=body.get("word_ids"),
    )


@route("GET", r"/api/study/sessions/(?P<study_sessions_id>[^/]+)/next")
def api_next_question(ctx):
    question = services.generate_question(ctx.db, ctx.users_id, ctx.path_int("study_sessions_id"))
    return {"finished": question is None, "question": question}


@route("POST", r"/api/study/sessions/(?P<study_sessions_id>[^/]+)/answers")
def api_submit_answer(ctx):
    body = ctx.json_body(required=("question_id", "answer"))
    return services.submit_answer(
        ctx.db,
        ctx.users_id,
        ctx.path_int("study_sessions_id"),
        body["question_id"],
        body["answer"],
        body.get("duration_ms", 0),
    )


@route("POST", r"/api/study/sessions/(?P<study_sessions_id>[^/]+)/finish")
def api_finish_session(ctx):
    return services.finish_study_session(ctx.db, ctx.users_id, ctx.path_int("study_sessions_id"))


@route("GET", r"/api/study/sessions/(?P<study_sessions_id>[^/]+)/report")
def api_session_report(ctx):
    return services.get_session_report(ctx.db, ctx.users_id, ctx.path_int("study_sessions_id"))


# ---------------------------------------------------------------------------
# 3.6 按日期查看记忆过的单词（#15）
# ---------------------------------------------------------------------------

@route("GET", r"/api/memory/words")
def api_memory_words(ctx):
    wordbooks_id = ctx.query_int("wordbooks_id", min_val=1)
    study_date = ctx.query_one("date") or None
    if study_date and not re.match(r"^\d{4}-\d{2}-\d{2}$", study_date):
        raise ApiError(ERR_PARAM, "date 须为 YYYY-MM-DD 格式")
    limit = services.parse_int(ctx.query_one("limit"), "limit", 500, 1, 2000)
    return services.get_memory_log(ctx.db, ctx.users_id, wordbooks_id, study_date, limit)


# ---------------------------------------------------------------------------
# 3.7 连词成句练习（#16）
# ---------------------------------------------------------------------------

@route("GET", r"/api/sentence/practice")
def api_sentence_practice(ctx):
    wordbooks_id = ctx.query_int("wordbooks_id", min_val=1)
    count = services.parse_int(ctx.query_one("count"), "count", 10, 1, 200)
    seed = ctx.query_one("seed") or None
    return services.get_sentence_practice(ctx.db, ctx.users_id, wordbooks_id, count, seed)


@route("POST", r"/api/sentence/records")
def api_sentence_record(ctx):
    body = ctx.json_body(required=("words_id",))
    words_id = services.parse_int(body.get("words_id"), "words_id", min_val=1)
    is_correct = bool(body.get("is_correct", False))
    return services.record_sentence_study(
        ctx.db, ctx.users_id, words_id, is_correct,
        user_answer=body.get("user_answer", ""),
        answer=body.get("answer", ""),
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
    server_version = "I Love Words v1/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[HTTP] %s - %s\n" % (self.address_string(), fmt % args))

    def end_headers(self):
        """统一为 API 成功/错误、静态资源与默认错误响应补齐 CORS 头。"""
        for key, value in _CORS_HEADERS:
            self.send_header(key, value)
        super().end_headers()

    def _write_json(self, status: int, payload: dict):
        raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self):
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

    def _serve_static(self, path: str) -> bool:
        """处理同源 GET 静态资源；返回 True 表示请求已响应，False 表示交由 API 分发。"""
        if path == "/api" or path.startswith("/api/"):
            return False
        decoded = unquote(path)
        rel = "index.html" if decoded in ("/", "/index.html") else decoded.lstrip("/")
        if (
            "\x00" in rel
            or "\\" in rel
            or ".." in decoded.replace("\\", "/").split("/")
            or os.path.splitext(rel)[1].lower() not in _STATIC_MIME
        ):
            self._write_json(404, {"code": 3001, "message": "资源不存在", "data": None})
            return True
        try:
            resolved = (WEB_ROOT / rel).resolve()
            if not resolved.is_relative_to(WEB_ROOT) or not resolved.is_file():
                self._write_json(404, {"code": 3001, "message": "资源不存在", "data": None})
                return True
            raw = resolved.read_bytes()
        except (OSError, ValueError):
            self._write_json(404, {"code": 3001, "message": "资源不存在", "data": None})
            return True
        self.send_response(200)
        self.send_header("Content-Type", _STATIC_MIME[os.path.splitext(rel)[1].lower()])
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        return True

    def _dispatch(self, method: str):
        try:
            split = urlsplit(self.path)
            path = split.path.rstrip("/") or "/"
            query = parse_qs(split.query, keep_blank_values=True)
            if method == "GET" and self._serve_static(path):
                return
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
                raise ApiError(3001, "接口不存在：%s %s" % (method, path), http_status=404)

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

            raw, content_type, body = self._read_body()
            ctx = RequestContext(self.server.db, user, token, params, query, body, raw, content_type)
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

    def do_OPTIONS(self):
        """CORS 预检请求：204 空响应，响应头由 end_headers 统一补齐。"""
        self.send_response(204)
        self.end_headers()


class AppServer(ThreadingHTTPServer):
    """携带数据库连接的多线程 HTTP 服务。"""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, db, handler_class=AppHandler):
        self.db = db
        super().__init__(server_address, handler_class)


def create_server(db_path=None, host: str = "127.0.0.1", port=None) -> AppServer:
    """初始化数据库并返回 HTTP 服务器实例（未开始监听）。"""
    db = init_app(db_path)
    resolved_port = int(port if port is not None else os.environ.get("PORT", "8050"))
    return AppServer((host, resolved_port), db)


def main():
    """命令行入口：启动服务并等待 Ctrl+C 优雅退出。"""
    db_path = os.environ.get("WORD_DB", DEFAULT_DB_PATH)
    port = int(os.environ.get("PORT", "8050"))
    host = os.environ.get("HOST", "127.0.0.1")
    server = create_server(db_path, host=host, port=port)
    print("=" * 60)
    print("《我爱背单词》v1 P0 后端服务已启动")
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
