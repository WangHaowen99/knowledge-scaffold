"""数据源连接器的子进程（ADR-0104；design/data-sources.md 第 8 节）：`python -m app.connector_gateway.source.worker`。

标准输入：第一行 JSON 头 `{entry, vendor, operation, config, egress, limits}`，第二行凭据 JSON，然后关闭。
标准输出：一行一个事件，只经 `SourceContext` 写；插件直接 print 的东西进标准错误，不会混进事件流。最后一个事件是 `done` 或 `error`。

启动顺序：读完输入 → 设资源上限 → 解析出口白名单里的主机 → 装审计钩子（不许起子进程）→ 登记限定范围的 vendor 导入器
→ 导入入口 → 调 `test(ctx)` 或 `collect(ctx)`。
"""

from __future__ import annotations

import importlib.util
from contextlib import contextmanager
from importlib.abc import MetaPathFinder
from importlib.machinery import PathFinder
import json
import sys
from pathlib import Path

from .errors import SourceError
from .guard import Guard, scrub
from .sdk import SourceContext

OPERATIONS = ("test", "collect")


def _limit(limits: dict) -> None:
    try:
        import resource
    except ImportError:  # 非 POSIX
        return
    for name, value in (("RLIMIT_AS", limits.get("memory_bytes")), ("RLIMIT_CPU", limits.get("cpu_seconds")),
                        ("RLIMIT_FSIZE", 16 * 1024 * 1024), ("RLIMIT_CORE", 0)):
        kind = getattr(resource, name, None)
        if kind is None or value is None:
            continue
        try:
            resource.setrlimit(kind, (int(value), int(value)))
        except (ValueError, OSError):  # macOS 不支持 RLIMIT_AS；容器里由 Linux 生效
            pass


@contextmanager
def _vendor_imports(entry: str, vendor: str):
    path = Path(entry).resolve(strict=True)
    if not vendor:
        yield
        return
    directory = Path(vendor).resolve(strict=True)
    if not directory.is_dir() or not directory.is_relative_to(path.parent):
        raise SourceError("crashed", "驱动目录必须在连接器目录内")
    # A vendor driver may override a fallback driver, but not the running
    # platform, an already imported module, or a standard-library module.
    names = {child.name.split(".", 1)[0] for child in directory.iterdir()}
    reserved = set(sys.stdlib_module_names) | {name.split(".", 1)[0] for name in sys.modules}
    if any(name in reserved and PathFinder.find_spec(name, [str(directory)]) is not None for name in names):
        raise SourceError("crashed", "驱动目录包含与平台或标准库重名的模块")

    class VendorImports(MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if path is None and fullname not in reserved:
                return PathFinder.find_spec(fullname, [str(directory)])
            return None

    finder = VendorImports()
    # Override filesystem fallbacks after builtin/frozen and other registered finders.
    sys.meta_path.insert(sys.meta_path.index(PathFinder), finder)
    try:
        yield
    finally:
        sys.meta_path.remove(finder)


def _load(entry: str, vendor: str):
    with _vendor_imports(entry, vendor):
        return _load_entry(Path(entry).resolve(strict=True))


def _load_entry(path: Path):
    spec = importlib.util.spec_from_file_location("onto_source_connector", path)
    if spec is None or spec.loader is None:
        raise SourceError("crashed", "入口文件读不了")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    stream = sys.stdin.buffer
    head = json.loads(stream.readline().decode("utf-8"))
    secret_line = stream.readline()
    stream.close()
    secret = json.loads(secret_line.decode("utf-8")) if secret_line.strip() else {}
    del secret_line
    _limit(head.get("limits") or {})
    out = sys.stdout
    out.reconfigure(encoding="utf-8")
    # 插件或驱动直接 print 的东西不能混进事件流
    sys.stdout = sys.stderr
    ctx = SourceContext(head, secret, out)
    operation = str(head.get("operation") or "")
    guard = Guard([dict(item) for item in head.get("egress") or []], [])
    sys.addaudithook(guard)

    def denied() -> bool:
        if not guard.denied:
            return False
        code, what = guard.denied[0]
        ctx._emit("error", code=code, message=f"不在白名单里：{what}")
        return True

    try:
        if operation not in OPERATIONS:
            raise SourceError("invalid_operation", operation)
        with _vendor_imports(str(head["entry"]), str(head.get("vendor") or "")):
            module = _load_entry(Path(head["entry"]).resolve(strict=True))
            handler = getattr(module, operation, None)
            if not callable(handler):
                raise SourceError("invalid_operation", f"插件没有 {operation}()")
            handler(ctx)
        # 插件吞掉了被拦的异常也算失败：它试图连白名单外的地方或起子进程
        if not denied():
            ctx._emit("done")
    except SourceError as exc:
        if not denied():
            ctx._emit("error", code=exc.code, message=scrub(exc.message, secret)[:300])
    except MemoryError:
        ctx._emit("error", code="memory", message="超出内存上限")
    except Exception as exc:  # noqa: BLE001 异常原文可能带连接串、密码：只报类型
        if not denied():
            ctx._emit("error", code="provider_error", message=type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
