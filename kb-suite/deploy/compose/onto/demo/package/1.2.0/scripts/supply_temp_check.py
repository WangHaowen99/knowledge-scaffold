"""二次网目标供水温度：按室外温度曲线线性插值，曲线两端之外取端点值；偏差 = 当前供水温度 − 目标值。

只做计算：室外温度来自提问，当前供水温度由调用方先查好。
"""

import argparse
import json
import math
import sys

# 《二次网运行调节规程》的室外温度曲线：(室外温度 ℃, 目标供水温度 ℃)
CURVE = [(-15, 60.0), (-5, 52.0), (5, 44.0), (10, 40.0)]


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
        fail("OUT_OF_RANGE", "--outdoor 要在 -50～50 ℃ 之间")
    if not 0 < current_supply < 100:
        fail("OUT_OF_RANGE", "--current-supply 要在 0～100 ℃ 之间")
    target = target_of(outdoor)
    return {"supply_target": round(target, 1), "deviation": round(current_supply - target, 1)}


def main() -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("--outdoor", type=number, required=True, help="室外温度，℃")
    parser.add_argument("--current-supply", type=number, required=True, help="当前二次网供水温度，℃")
    args = parser.parse_args()
    print(json.dumps(compute(args.outdoor, args.current_supply), ensure_ascii=False))


if __name__ == "__main__":
    main()
