"""二次网目标供水温度：按室外温度曲线线性插值，曲线两端之外取端点值；偏差 = 当前供水温度 − 目标值。

只做计算：室外温度来自提问，当前供水温度由调用方先查好。
"""

import argparse
import json
import logging
import math
import sys
from typing import TextIO

# 《二次网运行调节规程》的室外温度曲线：(室外温度 ℃, 目标供水温度 ℃)
CURVE = [(-15, 60.0), (-5, 52.0), (5, 44.0), (10, 40.0)]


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


def target_of(outdoor: float) -> float:
    if outdoor <= CURVE[0][0]:
        return CURVE[0][1]
    for (t1, s1), (t2, s2) in zip(CURVE, CURVE[1:]):
        if t1 <= outdoor <= t2:
            return s1 + (s2 - s1) * (outdoor - t1) / (t2 - t1)
    return CURVE[-1][1]


def compute(outdoor: float, current_supply: float) -> dict:
    if not -50 <= outdoor <= 50:
        raise PublicError("OUT_OF_RANGE", "--outdoor 要在 -50～50 ℃ 之间")
    if not 0 < current_supply < 100:
        raise PublicError("OUT_OF_RANGE", "--current-supply 要在 0～100 ℃ 之间")
    target = target_of(outdoor)
    return {"supply_target": round(target, 1), "deviation": round(current_supply - target, 1)}


def main() -> int:
    parser = Parser(description=__doc__)
    parser.add_argument("--outdoor", type=number, required=True, help="室外温度，℃")
    parser.add_argument("--current-supply", type=number, required=True, help="当前二次网供水温度，℃")
    try:
        args = parser.parse_args()
        result = compute(args.outdoor, args.current_supply)
    except PublicError as error:
        payload = {"code": error.code, "message": error.message}
        emit(sys.stderr, "ONTO_PUBLIC_ERROR:" + json.dumps(payload, ensure_ascii=False))
        return 1
    emit(sys.stdout, json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
