"""报修派单：把报修派给负责用户所在片区的运行班组，要求 2 小时内响应。

只做组装：片区和班组由调用方先查好。
"""

import argparse
import json
import logging
import sys
from typing import TextIO

RESPOND_WITHIN_HOURS = 2  # 《用户室温保障办法》：报修应在 2 小时内响应


class PublicError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def emit(stream: TextIO, message: str) -> None:
    logger = logging.getLogger(__name__)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("%s", message)
    finally:
        logger.removeHandler(handler)
        handler.close()


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        head, _, detail = message.partition(": ")
        if head == "the following arguments are required":
            raise PublicError("MISSING_ARGUMENT", "缺少参数 " + detail)
        if head.startswith("argument "):
            name = head.removeprefix("argument ")
            raise PublicError("INVALID_ARGUMENT", name + (" " + detail if detail.startswith("要") else " 的值不对"))
        raise PublicError("INVALID_ARGUMENT", "有不认识的参数")


def text(value: str) -> str:
    value = value.strip()
    if not value:
        raise argparse.ArgumentTypeError("要是非空文本")
    return value


def compute(user: str, district: str, team: str, issue: str) -> dict:
    return {"ticket": {"user": user, "district": district, "team": team, "issue": issue,
                       "respond_within_hours": RESPOND_WITHIN_HOURS}}


def main() -> int:
    parser = Parser(description=__doc__)
    parser.add_argument("--user", type=text, required=True, help="户号")
    parser.add_argument("--district", type=text, required=True, help="用户所在片区的名称")
    parser.add_argument("--team", type=text, required=True, help="负责该片区的运行班组名称")
    parser.add_argument("--issue", type=text, required=True, help="问题描述")
    try:
        args = parser.parse_args()
        result = compute(args.user, args.district, args.team, args.issue)
    except PublicError as error:
        payload = {"code": error.code, "message": error.message}
        emit(sys.stderr, "ONTO_PUBLIC_ERROR:" + json.dumps(payload, ensure_ascii=False))
        return 1
    emit(sys.stdout, json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
