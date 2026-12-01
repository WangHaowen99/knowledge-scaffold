"""判断软化水是否再生：出水硬度超过 0.03 mmol/L 时立即再生。

只做计算：出水硬度由调用方先查好或化验得到。
"""

import argparse
import json
import math
import sys

LIMIT = 0.03  # 规则「软化水硬度控制」，mmol/L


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


def compute(hardness: float) -> dict:
    if hardness < 0:
        fail("OUT_OF_RANGE", "--hardness 不能是负数")
    return {"hardness": hardness, "hardness_ok": hardness <= LIMIT, "regenerate": hardness > LIMIT, "limit": LIMIT}


def main() -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("--hardness", type=number, required=True, help="出水硬度，mmol/L")
    args = parser.parse_args()
    print(json.dumps(compute(args.hardness), ensure_ascii=False))


if __name__ == "__main__":
    main()
