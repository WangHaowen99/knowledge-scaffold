"""测试共用：补齐发布前必经的建模阶段（资料分析、对象、操作与通过的规则检查），保留项目已有的对象与操作。"""
from pathlib import Path

from app.services import publish_checks
from app.services.workspace import _git

VALID_OBJECT_MD = """# 对象描述
合成业务对象，仅用于测试。

# 对象别名
无

# 英文名称
object_demo

# 数据来源
无

# 关联对象
无

# 对象属性清单
| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 别名 | 规则 |
| --- | --- | --- | --- | --- | --- | --- |
| 编号 | id | 主键编号 | 是 | 文本 | 无 | 无 |
"""

VALID_OPERATION_MD = """# 业务描述
合成业务操作，仅用于测试。

# 与operation的关联
无

# 与object的关联
无

# 输入
| 参数名称 | 类型 | 必填 | 描述 |
| --- | --- | --- | --- |
| 编号 | 文本 | 是 | 对象编号 |

# 输出
| 参数名称 | 类型 | 描述 |
| --- | --- | --- |
| 结果 | 文本 | 处理结果 |

# 逻辑描述
根据输入编号执行合成业务处理并返回结果。
"""


def complete_publish_stages(root: Path, commit: bool = True) -> None:
    (root / "research").mkdir(exist_ok=True)
    (root / "research" / "report.md").write_text("# Synthetic research\n", encoding="utf-8")
    (root / "reports").mkdir(exist_ok=True)
    (root / "reports" / "validation.md").write_text("# Synthetic validation\n", encoding="utf-8")
    objects = root / "ontology" / "object"
    objects.mkdir(parents=True, exist_ok=True)
    if not any(path.name != "index.md" for path in objects.glob("*.md")):
        (objects / "object_demo.md").write_text(VALID_OBJECT_MD, encoding="utf-8")
    operations = root / "ontology" / "operation"
    if not any(path.name != "index.md" for path in operations.glob("*.md")) and not any(
            path.name != "index.md" for path in (root / "ontology" / "logic").glob("*.md")):
        operations.mkdir(parents=True, exist_ok=True)
        (operations / "operation_demo.md").write_text(VALID_OPERATION_MD, encoding="utf-8")
    if commit:
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "test: synthetic publish stages", "--allow-empty")
    publish_checks.run_and_record(root)
