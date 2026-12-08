"""补水量平衡：补水量合计与补水箱同期液位下降折算的水量比较，相对偏差超过 5% 要查明原因。

只做计算：补水量合计、补水箱容积和起止液位由调用方先查好。
液位下降折算的水量 = （起始液位 − 结束液位）÷ 100 × 容积；相对偏差 = |补水量 − 折算水量| ÷ 补水量。
"""

import argparse
import json
import logging
import math
import sys
from typing import TextIO

TOLERANCE = 0.05  # 《失水补水管理规定》：偏差超过 5% 时查明原因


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


def compute(makeup_total: float, tank_volume: float, level_start: float, level_end: float) -> dict:
    if makeup_total < 0:
        raise PublicError("OUT_OF_RANGE", "--makeup-total 不能是负数")
    if tank_volume <= 0:
        raise PublicError("OUT_OF_RANGE", "--tank-volume 要大于 0")
    for flag, level in (("--level-start", level_start), ("--level-end", level_end)):
        if not 0 <= level <= 100:
            raise PublicError("OUT_OF_RANGE", flag + " 要在 0～100 之间")
    drop = (level_start - level_end) / 100 * tank_volume
    gap = abs(makeup_total - drop) / makeup_total if makeup_total else 0.0
    return {"makeup": round(makeup_total, 1), "tank_drop": round(drop, 1), "balance_gap": round(gap, 3),
            "balanced": gap <= TOLERANCE, "tolerance": TOLERANCE}


def main() -> int:
    parser = Parser(description=__doc__)
    parser.add_argument("--makeup-total", type=number, required=True, help="补水量合计，m³")
    parser.add_argument("--tank-volume", type=number, required=True, help="补水箱容积，m³")
    parser.add_argument("--level-start", type=number, required=True, help="起始液位，占有效容积的 %%")
    parser.add_argument("--level-end", type=number, required=True, help="结束液位，占有效容积的 %%")
    try:
        args = parser.parse_args()
        result = compute(args.makeup_total, args.tank_volume, args.level_start, args.level_end)
    except PublicError as error:
        payload = {"code": error.code, "message": error.message}
        emit(sys.stderr, "ONTO_PUBLIC_ERROR:" + json.dumps(payload, ensure_ascii=False))
        return 1
    emit(sys.stdout, json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
