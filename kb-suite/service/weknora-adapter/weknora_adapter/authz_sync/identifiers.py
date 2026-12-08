def user_id(user: str) -> str:
    return f"ext:wk/{user}"


def space_id(tenant: int) -> str:
    return f"wk_t{tenant}"


def library_id(library: str) -> str:
    return f"wk_{library}"
