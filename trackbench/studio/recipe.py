"""Evaluate the workbench recipe language without running host Python."""

import ast
from copy import deepcopy
from math import isfinite
import operator
import json


def compile_recipe(code, current=None):
    if not isinstance(code, str) or not 0 < len(code) <= 24000:
        raise ValueError("请填写 1–24,000 字符的工程代码。")
    try:
        tree = ast.parse(code)
    except (SyntaxError, RecursionError) as exc:
        raise ValueError(f"代码语法有误（第 {getattr(exc, 'lineno', 1)} 行）。") from exc
    if sum(1 for _ in ast.walk(tree)) > 1500:
        raise ValueError("工程代码过长。")
    env = {"current": deepcopy(current or {})}
    ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}

    def expr(n):
        if isinstance(n, ast.Constant) and type(n.value) in (str, bool, int, float, type(None)):
            return n.value
        if isinstance(n, ast.Name) and n.id in env:
            return env[n.id]
        if isinstance(n, (ast.List, ast.Tuple)):
            return [expr(x) for x in n.elts]
        if isinstance(n, ast.Dict):
            value = {}
            for k, v in zip(n.keys, n.values):
                if k is None or not isinstance(key := expr(k), str):
                    raise ValueError("配方字典的字段名须为文字。")
                value[key] = expr(v)
            return value
        if isinstance(n, ast.Subscript):
            obj, key = expr(n.value), expr(n.slice)
            if type(obj) in (list, dict) and type(key) in (int, str):
                return obj[key]
        if isinstance(n, ast.UnaryOp) and type(n.op) in (ast.USub, ast.UAdd):
            value = expr(n.operand)
            if type(value) in (int, float):
                return -value if isinstance(n.op, ast.USub) else value
        if isinstance(n, ast.BinOp) and type(n.op) in ops:
            a, b = expr(n.left), expr(n.right)
            if all(type(k) in (int, float) and abs(k) <= 1e12 for k in (a, b)):
                value = ops[type(n.op)](a, b)
                if isfinite(value) and abs(value) <= 1e12:
                    return value
        raise ValueError("工程脚本支持变量、数值运算、列表、字典与字段索引。")

    result = None
    try:
        for stmt in tree.body:
            if result is not None:
                raise ValueError("build() 应位于脚本末尾。")
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                value = deepcopy(expr(stmt.value))
                if len(json.dumps(value, allow_nan=False)) > (1024*1024 if isinstance(value,dict) and 'settings' in value else 32000):
                    raise ValueError("配方值过大。")
                dest = stmt.targets[0]
                if isinstance(dest, ast.Name) and not dest.id.startswith("_") and dest.id != "build":
                    env[dest.id] = value
                elif isinstance(dest, ast.Subscript):
                    target = expr(dest.value)
                    key = expr(dest.slice)
                    if not (
                        (isinstance(target, dict) and isinstance(key, str))
                        or (isinstance(target, list) and type(key) is int)
                    ):
                        raise ValueError("无效的配方字段。")
                    target[key] = value
                else:
                    raise ValueError("请给变量或配方字段赋值。")
            elif (
                isinstance(stmt, ast.Expr)
                and isinstance(call := stmt.value, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "build"
                and len(call.args) == 1
                and not call.keywords
            ):
                result = expr(call.args[0])
            else:
                raise ValueError("请用 build(配方) 结束脚本。")
    except (KeyError, IndexError, TypeError, ArithmeticError, RecursionError) as exc:
        raise ValueError(f"第 {stmt.lineno} 行的字段或运算无效。") from exc
    if not isinstance(result, dict) or len(json.dumps(result, allow_nan=False)) > 1024*1024:
        raise ValueError("build() 需要有效的工程配方。")
    return result
