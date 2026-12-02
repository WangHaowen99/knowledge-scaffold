"""Expected visibility for the synthetic fixture in authz/model/tests/cases.md."""

LIBRARIES = {
    "l_chen": "L · 编辑创建的库",
    "l_du": "L · 管理员创建库",
    "l_lapsed": "L · 访客曾创建的库",
    "s_demo": "S · 管理员创建库",
    "f_shared": "F · 跨空间共享库",
    "f_admin": "F · 管理员共享库",
    "f_selected": "F · 指定库共享智能体关联库",
    "f_all": "F · 全库共享智能体场景库",
}
F_LIBRARIES = frozenset({"f_shared", "f_admin", "f_selected", "f_all"})
L_LIBRARIES = frozenset({"l_chen", "l_du", "l_lapsed"})
BASELINE = {
    "u_chen": L_LIBRARIES | {"f_shared", "f_selected"},
    "u_li": L_LIBRARIES | {"f_shared", "f_selected"},
    "u_wang": frozenset({"s_demo", "f_shared", "f_admin", "f_selected"}),
    "u_qian": F_LIBRARIES,
    "unlinked": frozenset(),
}


def expected_libraries(account: str, phase: str) -> frozenset[str]:
    expected = BASELINE[account]
    return expected | F_LIBRARIES if phase == "all" and account in {"u_chen", "u_li", "u_wang"} else expected
