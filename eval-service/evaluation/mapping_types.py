"""Reject incompatible typed projections while allowing text-backed imports."""
import re


def family(value):
    token = re.split(r'[ (\[]', str(value or '').strip().casefold())[0]
    if token in ('整数', '数值', '数字', '小数', '浮点数', '长整数', 'int', 'integer', 'bigint', 'smallint',
                 'tinyint', 'number', 'numeric', 'double', 'real', 'float', 'decimal', 'long'):
        return 'number'
    if token in ('日期', '时间', '日期时间', '时间戳', 'date', 'time', 'timestamp', 'datetime', 'timestamptz'):
        return 'date'
    if token in ('布尔', '布尔值', 'bool', 'boolean'):
        return 'boolean'
    return None


def incompatible(expected, actual):
    required = family(expected)
    detected = family(actual)
    return bool(required and detected and required != detected)
