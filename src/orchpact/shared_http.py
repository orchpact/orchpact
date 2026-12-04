"""HTTPS reverse proxy boundary for the shared author and reader listeners."""

from html import escape
from http.cookies import CookieError, SimpleCookie
from importlib.resources import files
import re
from urllib.parse import parse_qs, quote, urlsplit

import psycopg

from .app_http import APP_PAGE, RequestError
from .hosting import SESSION_LIFETIME, https_origin


def _return_path(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\\\x00-\x20\x7f]", value):
        return "/"
    if APP_PAGE.fullmatch(value.partition("?")[0]):
        return value
    return "/"


class SharedAccess:
    def __init__(self, access, origin, surface):
        self.access, self.origin, self.surface = access, origin, surface
        self.authority = https_origin(origin)[1]
        self.cookie = "__Host-orchpact_" + surface

    def check_origin(self, request):
        if request.headers.get_all("Host", []) != [self.authority]:
            raise RequestError(403, "请求主机与配置的共享服务不匹配。")
        origins = request.headers.get_all("Origin", [])
        if (origins or request.command == "POST") and origins != [self.origin]:
            raise RequestError(403, "请求来源不匹配。")
        if request.headers.get("Sec-Fetch-Site") == "cross-site" and request.path.startswith("/api/"):
            raise RequestError(403, "不接受跨站请求。")

    def _browser(self, request):
        cookies = SimpleCookie()
        try:
            cookies.load(request.headers.get("Cookie", ""))
        except CookieError:
            return None
        cookie = cookies.get(self.cookie)
        return cookie.value if cookie else None

    def _sign_in_page(self, request, target, *, error=""):
        template = files("orchpact").joinpath("static", "canvas", "login.html").read_text(encoding="utf-8")
        label = "作者工作台" if self.surface == "author" else "工作空间应用"
        html = (template.replace("__SIGN_IN_LABEL__", label)
                .replace("__SIGN_IN_ERROR__", f'<p role="alert">{escape(error)}</p>' if error else "")
                .replace("__RETURN_PATH__", escape(target)))
        request._send(401 if error else 200, html.encode(), "text/html; charset=utf-8",
                      referrer_policy="same-origin")

    def _login(self, request):
        if request.command == "GET":
            try:
                query = parse_qs(urlsplit(request.path).query, max_num_fields=1)
            except ValueError as error:
                raise RequestError(400, "登录链接无效。") from error
            self._sign_in_page(request, _return_path(query.get("next", ["/"])[0]))
            return
        if request.headers.get_content_type() != "application/x-www-form-urlencoded":
            raise RequestError(415, "需要提交登录表单。")
        lengths = request.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or re.fullmatch(r"[0-9]{1,4}", lengths[0]) is None or not 0 < int(lengths[0]) <= 4096:
            raise RequestError(413, "登录请求大小无效。")
        try:
            payload = parse_qs(request.rfile.read(int(lengths[0])).decode("ascii"), strict_parsing=True,
                               max_num_fields=2, keep_blank_values=True)
        except (UnicodeError, ValueError) as error:
            raise RequestError(400, "登录请求无效。") from error
        if payload.keys() != {"code", "next"} or any(len(value) != 1 for value in payload.values()):
            raise RequestError(400, "登录请求无效。")
        target = _return_path(payload["next"][0])
        browser = self.access.exchange(payload["code"][0].strip(), self.surface)
        if browser is None:
            self._sign_in_page(request, target, error="登录码无效或已过期，请向工作空间管理员获取新登录码。")
            return
        cookie = f"{self.cookie}={browser}; Path=/; HttpOnly; Secure; SameSite=Lax"
        cookie += f"; Max-Age={int(SESSION_LIFETIME.total_seconds())}"
        request._send(303, b"", "text/plain", headers=[("Location", target), ("Set-Cookie", cookie)])

    def authorize(self, request, path):
        if request.command == "GET" and path == "/healthz":
            try:
                ready = self.access.ready()
            except psycopg.Error:
                ready = False
            request._json(200 if ready else 503, {"status": "ready" if ready else "unavailable"})
            return False
        if path == "/login":
            self._login(request)
            return False
        if request.command == "GET" and path.startswith("/assets/"):
            return True
        request.member = self.access.identity(self._browser(request), self.surface)
        if request.member is not None:
            return True
        if request.command == "GET" and (path == "/" or APP_PAGE.fullmatch(path)):
            location = "/login?next=" + quote(_return_path(request.path), safe="")
            request._send(303, b"", "text/plain", headers=[("Location", location)])
            return False
        raise RequestError(401, "请在当前入口重新登录。")
