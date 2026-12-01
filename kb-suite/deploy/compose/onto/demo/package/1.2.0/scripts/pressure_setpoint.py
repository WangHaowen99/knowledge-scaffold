"""校核定压点新设定值：每次调整幅度不超过 0.02 MPa，超出时按 0.02 MPa 截断。

只做计算：当前设定压力由调用方先查好，目标压力来自调度要求。
"""

import argparse
import json
import math
import sys

MAX_STEP = 0.02  # 《定压补水系统运行规程》：每次调整幅度不超过 0.02 MPa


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


def compute(current: float, target: float) -> dict:
    for flag, value in (("--current", current), ("--target", target)):
        if value <= 0:
            fail("OUT_OF_RANGE", flag + " 要大于 0")
    step = max(-MAX_STEP, min(MAX_STEP, target - current))
    return {"setpoint": round(current + step, 3), "step": round(step, 3),
            "clipped": abs(target - current) > MAX_STEP, "max_step": MAX_STEP}


def main() -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("--current", type=number, required=True, help="当前设定压力，MPa")
    parser.add_argument("--target", type=number, required=True, help="目标压力，MPa")
    args = parser.parse_args()
    print(json.dumps(compute(args.current, args.target), ensure_ascii=False))


if __name__ == "__main__":
    main()
