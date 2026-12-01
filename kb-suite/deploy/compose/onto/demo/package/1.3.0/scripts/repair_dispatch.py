"""报修派单：把报修派给负责用户所在片区的运行班组，要求 2 小时内响应。

只做组装：片区和班组由调用方先查好。
"""

import argparse
import json
import sys

RESPOND_WITHIN_HOURS = 2  # 《用户室温保障办法》：报修应在 2 小时内响应


def fail(code: str, message: str) -> None:
    print("ONTO_PUBLIC_ERROR:" + json.dumps({"code": code, "message": message}, ensure_ascii=False), file=sys.stderr)
    sys.exit(1)


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        head, _, detail = message.partition(": ")
        if head == "the following arguments are required":
            fail("MISSING_ARGUMENT", "缺少参数 " + detail)
        if head.startswith("argument "):
            name = head.removeprefix("argument ")
            fail("INVALID_ARGUMENT", name + (" " + detail if detail.startswith("要") else " 的值不对"))
        fail("INVALID_ARGUMENT", "有不认识的参数")


def text(value: str) -> str:
    value = value.strip()
    if not value:
        raise argparse.ArgumentTypeError("要是非空文本")
    return value


def compute(user: str, district: str, team: str, issue: str) -> dict:
    return {"ticket": {"user": user, "district": district, "team": team, "issue": issue,
                       "respond_within_hours": RESPOND_WITHIN_HOURS}}


def main() -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("--user", type=text, required=True, help="户号")
    parser.add_argument("--district", type=text, required=True, help="用户所在片区的名称")
    parser.add_argument("--team", type=text, required=True, help="负责该片区的运行班组名称")
    parser.add_argument("--issue", type=text, required=True, help="问题描述")
    args = parser.parse_args()
    print(json.dumps(compute(args.user, args.district, args.team, args.issue), ensure_ascii=False))


if __name__ == "__main__":
    main()
