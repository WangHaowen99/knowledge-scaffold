"""判断软化水是否再生：出水硬度超过 0.03 mmol/L 时立即再生。

只做计算：出水硬度由调用方先查好或化验得到。
"""

import argparse
import json
import logging
import math
import sys
from typing import TextIO

LIMIT = 0.03  # 规则「软化水硬度控制」，mmol/L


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


def number(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("要是数字")
    return value


def compute(hardness: float) -> dict:
    if hardness < 0:
        raise PublicError("OUT_OF_RANGE", "--hardness 不能是负数")
    return {"hardness": hardness, "hardness_ok": hardness <= LIMIT, "regenerate": hardness > LIMIT, "limit": LIMIT}


def main() -> int:
    parser = Parser(description=__doc__)
    parser.add_argument("--hardness", type=number, required=True, help="出水硬度，mmol/L")
    try:
        args = parser.parse_args()
        result = compute(args.hardness)
    except PublicError as error:
        payload = {"code": error.code, "message": error.message}
        emit(sys.stderr, "ONTO_PUBLIC_ERROR:" + json.dumps(payload, ensure_ascii=False))
        return 1
    emit(sys.stdout, json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
