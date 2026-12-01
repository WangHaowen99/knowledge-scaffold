"""失水率 = 补水量合计 ÷ 循环水量合计 × 100，保留两位。

只做计算：两个合计值由调用方先查好，取同一时段、同一单位（m³）。是否要上报、查漏由规则判断，不在这里。
"""

import argparse
import json
import math
import sys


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


def compute(makeup_total: float, circulation_total: float) -> dict:
    if makeup_total < 0:
        fail("OUT_OF_RANGE", "--makeup-total 不能是负数")
    if circulation_total <= 0:
        fail("OUT_OF_RANGE", "--circulation-total 要大于 0")
    rate = round(makeup_total / circulation_total * 100, 2)
    return {"loss_rate": rate}


def main() -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("--makeup-total", type=number, required=True, help="补水量合计，m³")
    parser.add_argument("--circulation-total", type=number, required=True, help="循环水量合计，m³")
    args = parser.parse_args()
    print(json.dumps(compute(args.makeup_total, args.circulation_total), ensure_ascii=False))


if __name__ == "__main__":
    main()
