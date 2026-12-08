import fcntl
import ipaddress
import json
import logging
import os
import re
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


def emit(text):
    out = logging.getLogger("authz_fixture.stdout")
    if not out.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        out.addHandler(handler)
        out.propagate = False
        out.setLevel(logging.INFO)
    out.info("%s", text)


DIRECTORY = Path.home() / ".config" / "ks-authz"
FIXTURE = DIRECTORY / "weknora-fixture.json"
OBSERVED = DIRECTORY / "weknora-observed.json"
MODEL_TESTS = Path(__file__).resolve().parents[5] / "authz" / "model" / "tests"
OWNERS = {"L": "u_zhou", "S": "bootstrap", "F": "u_zhao"}
USERS = {
    "u_zhou": ("L", "owner"),
    "u_chen": ("L", "contributor"),
    "u_du": ("L", "admin"),
    "u_li": ("L", "viewer"),
    "u_invited": ("L", "invited"),
    "u_wang": ("S", "admin"),
    "u_sun": ("S", "viewer"),
    "u_zhao": ("F", "owner"),
    "u_qian": ("F", "contributor"),
}
LIBRARIES = {
    "l_chen": "u_chen",
    "l_du": "u_du",
    "l_lapsed": "u_li",
    "s_demo": "u_wang",
    "f_shared": "u_zhao",
    "f_admin": "u_zhao",
    "f_selected": "u_zhao",
    "f_all": "u_zhao",
}
AGENTS = {"aselected": ("selected", ("f_selected",)), "aall": ("all", ())}
KEYS = ("full", "retrieve", "expired", "no-expiry", "revoked")
PHASES = ("baseline", "all")


class FixtureError(Exception):
    pass


def private_read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW, 0o600)
    try:
        stream = os.fdopen(fd)
    except OSError:
        os.close(fd)
        raise
    with stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
            raise FixtureError("本地状态文件必须由当前用户持有且权限为 600")
        return json.load(stream)


def private_write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def exclusive():
    DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(DIRECTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, 0o700)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise FixtureError("本地状态目录必须由当前用户持有且不可被其他用户访问")
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def rows(value):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise FixtureError("API 列表结构异常")
    return value


def one(values, field, expected):
    matches = [item for item in rows(values) if item.get(field) == expected]
    if len(matches) > 1:
        raise FixtureError("合成对象不唯一，停止写入")
    return next(iter(matches), None)


def summary(status, payload):
    if 200 <= status < 300:
        return None
    error = payload.get("error", {})
    if isinstance(error, dict):
        error_text = str(error.get("message", ""))
    else:
        error_text = error if isinstance(error, str) else ""
    message = (error_text + " " + str(payload.get("message", ""))).lower()
    categories = (
        ("outside this workspace", "密钥白名单不允许跨空间库"),
        ("target workspace", "目标工作空间不可访问"),
        ("public registration is disabled", "公开注册已禁用"),
        ("ssrf", "模型地址未通过出站校验"),
        ("embedding", "嵌入模型错误"),
        ("vector store", "向量存储错误"),
        ("rerank model", "重排模型错误"),
        ("shared agent", "共享智能体请求未通过"),
        ("permission", "权限不足"),
        ("not found", "资源未找到"),
        ("invalid", "请求或凭据无效"),
    )
    for fragment, label in categories:
        if fragment in message:
            return label
    return {401: "身份认证失败", 403: "访问被拒绝", 404: "资源未找到"}.get(status, "其他 HTTP 错误（未保留原文）")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class API:
    def __init__(self):
        value = os.environ.get("WEKNORA_BASE_URL", "").rstrip("/")
        url = urlsplit(value)
        try:
            loopback = ipaddress.ip_address(url.hostname or "").is_loopback
        except ValueError:
            loopback = url.hostname == "localhost"
        invalid_origin = not loopback or url.scheme not in ("http", "https") or url.username is not None
        invalid_path = url.path not in ("", "/api/v1") or bool(url.query or url.fragment)
        if invalid_origin or invalid_path:
            raise FixtureError("WEKNORA_BASE_URL 必须指向本机回环实例，可带 /api/v1")
        self.origin = f"{url.scheme}://{url.netloc}"
        self.client = build_opener(ProxyHandler({}), NoRedirect())

    def call(self, method, path, *, token=None, tenant=None, key=None, data=None, query=None):
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if key:
            headers["X-API-Key"] = key
        if tenant is not None:
            headers["X-Tenant-ID"] = str(tenant)
        if data is not None:
            headers["Content-Type"] = "application/json"
        url = f"{self.origin}/api/v1{path}" + (f"?{urlencode(query)}" if query else "")
        request = Request(url, headers=headers, method=method, data=None if data is None else json.dumps(data).encode())
        try:
            try:
                with self.client.open(request, timeout=15) as response:
                    status = response.code
                    try:
                        payload = json.load(response)
                    except ValueError:
                        payload = {}
            except HTTPError as error:
                with error:
                    status = error.code
                    try:
                        payload = json.load(error)
                    except ValueError:
                        payload = {}
        except (OSError, URLError):
            raise FixtureError(f"{method} {self.safe_path(path)}：连接失败或超时") from None
        return status, payload if isinstance(payload, dict) else {}

    @staticmethod
    def safe_path(path):
        return re.sub(r"(?<=/)(?:[\da-f]{8}-[\da-f-]{27}|\d+)(?=/|$)", ":id", path)

    def require(self, method, path, **kwargs):
        status, payload = self.call(method, path, **kwargs)
        if not 200 <= status < 300 or payload.get("success") is not True:
            details = summary(status, payload) or "API 响应结构异常"
            raise FixtureError(f"{method} {self.safe_path(path)}：HTTP {status}，{details}")
        return payload.get("data", payload)

    def login(self, account):
        return self.require(
            "POST",
            "/auth/login",
            data={
                "email": account["email"],
                "password": account["password"],
            },
        )


def fixture_for(api):
    fixture = private_read(FIXTURE)
    if fixture.get("origin") != api.origin:
        raise FixtureError("当前实例与本地状态绑定的实例不一致")
    return fixture
