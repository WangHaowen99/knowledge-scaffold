"""报告条目解析门面：平台与工作区流程探针共用镜像中的同一份实现。"""

from .packs import contracts

_parser = contracts.default().load("report_items")
parse = _parser.parse
parse_codegen = _parser.parse_codegen
explicit_severity = _parser.explicit_severity
status_of = _parser.status_of
pending_count = _parser.pending_count
