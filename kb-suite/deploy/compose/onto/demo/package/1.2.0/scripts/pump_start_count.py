"""补水泵启停频次 = 启动次数 ÷ 运行小时（不足 1 小时按 1 小时），保留一位；超过每小时 6 次建议切换备用泵。

只做计算：启动次数和运行小时由调用方从补水泵当日的运行状态先统计好。
"""

import argparse
import json
import math
import sys

LIMIT = 6.0  # 《补水泵运行维护手册》：每小时启停超过 6 次时检查定压控制参数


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


def count(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("要是整数") from None


def compute(starts: int, run_hours: float) -> dict:
    if starts < 0:
        fail("OUT_OF_RANGE", "--starts 不能是负数")
    if not 0 <= run_hours <= 24:
        fail("OUT_OF_RANGE", "--run-hours 要在 0～24 之间")
    rate = round(starts / max(1.0, run_hours), 1)
    switch = rate > LIMIT
    reason = f"启停频次 {rate} 次/小时，超过 {LIMIT:g} 次/小时" if switch else ""
    return {"start_rate": rate, "switch": switch, "reason": reason, "limit": LIMIT}


def main() -> None:
    parser = Parser(description=__doc__)
    parser.add_argument("--starts", type=count, required=True, help="当日启动次数")
    parser.add_argument("--run-hours", type=number, required=True, help="当日运行小时，h")
    args = parser.parse_args()
    print(json.dumps(compute(args.starts, args.run_hours), ensure_ascii=False))


if __name__ == "__main__":
    main()
