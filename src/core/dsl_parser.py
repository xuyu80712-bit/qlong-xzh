"""
DSL 公式解析：语法解析 → 白名单校验 → 在 pandas 数据上求值

- DSLParser：解析表达式，可配合 DSLContext 校验变量是否存在
- NaturalLanguageDSLParser：把中文术语（可多个，用 "+" 或 "加" 连接）转换成表达式
- evaluate：用 DataFrame 求值，返回与数据等长的 Series

只允许 FUNCTIONS 中登记的函数和运算符，不使用 eval。
"""
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- AST
@dataclass(frozen=True)
class Num:
    value: Union[int, float]


@dataclass(frozen=True)
class Var:
    name: str


@dataclass(frozen=True)
class Call:
    """函数调用。方法写法 a.f(b) 解析为 Call('f', (Var('a'), Var('b')), method=True)"""
    name: str
    args: Tuple[Any, ...]
    method: bool = False


@dataclass(frozen=True)
class BinOp:
    op: str  # + - * / ^ > < >= <= == != & |
    left: Any
    right: Any


@dataclass(frozen=True)
class Unary:
    op: str  # - 或 not
    operand: Any


def _fmt(node) -> str:
    if isinstance(node, Num):
        return repr(node.value)
    if isinstance(node, Var):
        return node.name
    if isinstance(node, Unary):
        return f"{node.op}({_fmt(node.operand)})"
    if isinstance(node, Call):
        if node.method:
            target, rest = node.args[0], node.args[1:]
            return f"{_fmt(target)}.{node.name}({', '.join(_fmt(a) for a in rest)})"
        return f"{node.name}({', '.join(_fmt(a) for a in node.args)})"
    return f"({_fmt(node.left)} {node.op} {_fmt(node.right)})"


def _walk(node, out_vars: List[str], out_funcs: List[str]):
    if isinstance(node, Var):
        if node.name not in out_vars:
            out_vars.append(node.name)
    elif isinstance(node, Call):
        if node.name not in out_funcs:
            out_funcs.append(node.name)
        for a in node.args:
            _walk(a, out_vars, out_funcs)
    elif isinstance(node, BinOp):
        _walk(node.left, out_vars, out_funcs)
        _walk(node.right, out_vars, out_funcs)
    elif isinstance(node, Unary):
        _walk(node.operand, out_vars, out_funcs)


# ---------------------------------------------------------------- 函数实现
def _series(x) -> pd.Series:
    return x if isinstance(x, pd.Series) else pd.Series(np.asarray(x, dtype=float))


def _rsi(s: pd.Series, n: int = 14) -> pd.Series:
    delta = s.diff()
    gain = delta.clip(lower=0).rolling(n).mean()
    loss = (-delta.clip(upper=0)).rolling(n).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).where(loss > 0, 100.0).where(loss.notna())


def _macd(s: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.Series:
    return s.ewm(span=fast, adjust=False).mean() - s.ewm(span=slow, adjust=False).mean()


def _if_then_else(cond, a, b):
    cond = _series(cond)
    return pd.Series(np.where(cond.astype(bool), a, b), index=cond.index)


def _round(s, digits: int = 0):
    return _series(s).round(int(digits))


def _shift(s, n: int = 1):
    return _series(s).shift(int(n))


def _pct_change(s, n: int = 1):
    return _series(s).pct_change(int(n))


def _diff(s, n: int = 1):
    return _series(s).diff(int(n))


def _rolling(fn: str):
    def call(s, n: int):
        return getattr(_series(s).rolling(int(n)), fn)()
    return call


def _ema(s, span: int):
    return _series(s).ewm(span=int(span), adjust=False).mean()


def _keep(s):
    return _series(s)


FUNCTIONS: Dict[str, Any] = {
    "abs": lambda s: _series(s).abs(),
    "log": lambda s: np.log(_series(s)),
    "exp": lambda s: np.exp(_series(s)),
    "sqrt": lambda s: np.sqrt(_series(s)),
    "sign": lambda s: np.sign(_series(s)),
    "floor": lambda s: np.floor(_series(s)),
    "ceil": lambda s: np.ceil(_series(s)),
    "round": _round,
    "shift": _shift,
    "pct_change": _pct_change,
    "diff": _diff,
    "cummax": lambda s: _series(s).cummax(),
    "cummin": lambda s: _series(s).cummin(),
    "cumsum": lambda s: _series(s).cumsum(),
    "rank": lambda s: _series(s).rank(pct=True),
    "ma": _rolling("mean"),
    "rolling_mean": _rolling("mean"),
    "rolling_std": _rolling("std"),
    "rolling_max": _rolling("max"),
    "rolling_min": _rolling("min"),
    "rolling_sum": _rolling("sum"),
    "ema": _ema,
    "rsi": _rsi,
    "macd": _macd,
    "if_then_else": _if_then_else,
}


def list_functions() -> List[str]:
    """DSL 支持的函数名"""
    return sorted(FUNCTIONS)


# ---------------------------------------------------------------- 词法与语法
_TOKEN = re.compile(
    r"(?P<ws>\s+)"
    r"|(?P<num>\d+\.\d+|\.\d+|\d+)"
    r"|(?P<name>[A-Za-z_]\w*)"
    r"|(?P<op>>=|<=|==|!=|[+\-*/^()<>,&|.])"
)
_KEYWORDS = {"and": "&", "or": "|", "not": "not"}


class DSLSyntaxError(ValueError):
    pass


def _tokenize(text: str) -> List[Tuple[str, str, int]]:
    tokens, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise DSLSyntaxError(f"非法字符 {text[pos]!r}（位置 {pos}）")
        kind = m.lastgroup
        if kind != "ws":
            value = m.group()
            if kind == "name" and value in _KEYWORDS:
                tokens.append(("op", _KEYWORDS[value], m.start()))
            else:
                tokens.append((kind, value, m.start()))
        pos = m.end()
    tokens.append(("eof", "", len(text)))
    return tokens


class _Parser:
    def __init__(self, text: str):
        self.tokens = _tokenize(text)
        self.i = 0
        self.text = text

    @property
    def cur(self):
        return self.tokens[self.i]

    def eat(self, kind: str, value: Optional[str] = None):
        k, v, pos = self.cur
        if k != kind or (value is not None and v != value):
            want = value if value is not None else {"num": "数字", "name": "名称", "eof": "表达式结尾"}[kind]
            got = "表达式结尾" if k == "eof" else repr(v)
            raise DSLSyntaxError(f"位置 {pos}：应为 {want}，实际为 {got}")
        self.i += 1
        return v

    def peek(self, value: str) -> bool:
        return self.cur[0] == "op" and self.cur[1] == value

    def parse(self):
        node = self.or_()
        if self.cur[0] != "eof":
            k, v, pos = self.cur
            raise DSLSyntaxError(f"位置 {pos}：表达式已结束，其后还有 {v!r}")
        return node

    def or_(self):
        node = self.and_()
        while self.peek("|"):
            self.eat("op")
            node = BinOp("|", node, self.and_())
        return node

    def and_(self):
        node = self.cmp()
        while self.peek("&"):
            self.eat("op")
            node = BinOp("&", node, self.cmp())
        return node

    def cmp(self):
        node = self.add()
        while self.cur[0] == "op" and self.cur[1] in (">", "<", ">=", "<=", "==", "!="):
            op = self.eat("op")
            node = BinOp(op, node, self.add())
        return node

    def add(self):
        node = self.mul()
        while self.cur[0] == "op" and self.cur[1] in ("+", "-"):
            op = self.eat("op")
            node = BinOp(op, node, self.mul())
        return node

    def mul(self):
        node = self.unary()
        while self.cur[0] == "op" and self.cur[1] in ("*", "/"):
            op = self.eat("op")
            node = BinOp(op, node, self.unary())
        return node

    def unary(self):
        if self.cur[0] == "op" and self.cur[1] in ("-", "not"):
            op = self.eat("op")
            return Unary(op, self.unary())
        return self.power()

    def power(self):
        node = self.postfix()
        if self.peek("^"):
            self.eat("op")
            node = BinOp("^", node, self.unary())  # 右结合
        return node

    def postfix(self):
        node = self.atom()
        while self.peek("."):
            self.eat("op")
            name = self.eat("name").lower()
            self.eat("op", "(")
            args = self.args()
            node = Call(name, (node, *args), method=True)
        return node

    def args(self):
        args = []
        if not self.peek(")"):
            args.append(self.or_())
            while self.peek(","):
                self.eat("op")
                args.append(self.or_())
        self.eat("op", ")")
        return args

    def atom(self):
        k, v, pos = self.cur
        if k == "num":
            self.eat("num")
            return Num(int(v)) if "." not in v else Num(float(v))
        if k == "name":
            self.eat("name")
            if self.peek("("):
                self.eat("op", "(")
                return Call(v.lower(), tuple(self.args()))
            return Var(v)
        if k == "op" and v == "(":
            self.eat("op")
            node = self.or_()
            self.eat("op", ")")
            return node
        got = "表达式结尾" if k == "eof" else repr(v)
        raise DSLSyntaxError(f"位置 {pos}：此处应为数字、变量或 '('，实际为 {got}")


# ---------------------------------------------------------------- 解析结果与上下文
@dataclass
class DSLContext:
    """变量的来源：{变量名: 说明}。给出后，表达式中出现未知变量会被判为无效"""
    variables: Dict[str, str] = field(default_factory=dict)


@dataclass
class ParsedExpression:
    original: str
    ast: Any = None
    variable_names: List[str] = field(default_factory=list)
    function_names: List[str] = field(default_factory=list)
    is_valid: bool = True
    errors: List[str] = field(default_factory=list)

    @property
    def expression(self) -> str:
        """由语法树还原的规范形式"""
        return _fmt(self.ast) if self.ast is not None else ""

    def evaluate(self, data: pd.DataFrame) -> pd.Series:
        """在 DataFrame 上求值，返回与 data 等长的 Series"""
        if not self.is_valid:
            raise ValueError("表达式无效，无法求值：" + "; ".join(self.errors))
        return evaluate_ast(self.ast, data)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "original": self.original,
            "expression": self.expression,
            "is_valid": self.is_valid,
            "errors": self.errors,
            "variables": self.variable_names,
            "functions": self.function_names,
        }


class DSLParser:
    def parse(self, expression: str, context: Optional[DSLContext] = None) -> ParsedExpression:
        if not expression or not expression.strip():
            return ParsedExpression(expression or "", is_valid=False, errors=["表达式为空"])
        try:
            ast = _Parser(expression).parse()
        except DSLSyntaxError as e:
            return ParsedExpression(expression, is_valid=False, errors=[f"语法错误：{e}"])

        variables, functions = [], []
        _walk(ast, variables, functions)
        errors = []
        unknown = [f for f in functions if f not in FUNCTIONS]
        if unknown:
            errors.append(f"未实现的函数：{', '.join(unknown)}")
        if context is not None:
            missing = [v for v in variables if v not in context.variables]
            if missing:
                errors.append(f"未知变量：{', '.join(missing)}")
        return ParsedExpression(expression, ast, variables, functions, not errors, errors)


class NaturalLanguageDSLParser:
    """中文术语 → 表达式。多个术语用 +、加、, 或空格连接"""

    NL_TERMS: List[Tuple[str, str]] = [
        ("相对强弱", "rsi(close, 14)"),
        ("乖离率", "close / ma(close, 5) - 1"),
        ("成交量", "volume.pct_change().rolling_mean(5)"),
        ("波动率", "close.pct_change().rolling_std(20)"),
        ("动量", "close / close.shift(20) - 1"),
        ("换手率", "turnover_rate"),
        ("收盘价", "close"),
        ("开盘价", "open"),
        ("均线", "ma(close, 20)"),
        ("MACD", "macd(close, 12, 26, 9)"),
        ("市值", "market_cap"),
    ]
    _SEPARATOR = re.compile(r"[+\-加,，、和与及\s]")

    def __init__(self, parser: Optional[DSLParser] = None):
        self.parser = parser or DSLParser()

    def to_expression(self, text: str) -> Tuple[str, List[str]]:
        """返回 (表达式, 错误列表)。没有识别到术语时 errors 为 ["__fallback__"]"""
        if not text or not text.strip():
            return "", ["描述为空"]
        low = text.lower()
        found = []
        for term, expr in self.NL_TERMS:
            start = low.find(term.lower())
            if start >= 0:
                found.append((start, term, expr))
        if not found:
            return "", ["__fallback__"]
        found.sort()
        rest = low
        for _, term, _ in found:
            rest = rest.replace(term.lower(), " ")
        leftover = self._SEPARATOR.sub("", rest)
        if leftover:
            return "", [f"有无法识别的部分：{leftover!r}"]
        return " + ".join(f"({expr})" for _, _, expr in found), []

    def _fallback(self, text: str, context) -> ParsedExpression:
        fallback = self.parser.parse(text, context)
        if not fallback.is_valid:
            return ParsedExpression(text, is_valid=False, errors=[
                f"没有识别到已知术语，也不是合法表达式：{'；'.join(fallback.errors)}"])
        return fallback

    def parse(self, text: str, context: Optional[DSLContext] = None) -> ParsedExpression:
        expr, errors = self.to_expression(text)
        if errors == ["__fallback__"]:
            return self._fallback(text, context)
        if errors:
            return ParsedExpression(text, is_valid=False, errors=errors)
        parsed = self.parser.parse(expr, context)
        parsed.original = text
        return parsed


# ---------------------------------------------------------------- 求值
def _binop(op: str, a, b):
    if op == "&":
        return np.asarray(a, dtype=bool) & np.asarray(b, dtype=bool)
    if op == "|":
        return np.asarray(a, dtype=bool) | np.asarray(b, dtype=bool)
    return {
        "+": np.add, "-": np.subtract, "*": np.multiply, "/": np.true_divide, "^": np.power,
        ">": np.greater, "<": np.less, ">=": np.greater_equal, "<=": np.less_equal,
        "==": np.equal, "!=": np.not_equal,
    }[op](a, b)


def evaluate_ast(node, data: pd.DataFrame):
    """对语法树求值。变量取 data 的列；未知变量、参数个数不对都会抛出 ValueError"""
    if isinstance(node, Num):
        return node.value
    if isinstance(node, Var):
        if node.name not in data.columns:
            raise ValueError(f"数据中没有变量 {node.name!r}")
        return pd.to_numeric(data[node.name], errors="coerce")
    if isinstance(node, Unary):
        v = evaluate_ast(node.operand, data)
        return np.logical_not(np.asarray(v, dtype=bool)) if node.op == "not" else np.negative(v)
    if isinstance(node, BinOp):
        return _binop(node.op, evaluate_ast(node.left, data), evaluate_ast(node.right, data))
    if isinstance(node, Call):
        fn = FUNCTIONS.get(node.name)
        if fn is None:
            raise ValueError(f"未实现的函数：{node.name}")
        args = [evaluate_ast(a, data) for a in node.args]
        try:
            return fn(*args)
        except TypeError as e:
            raise ValueError(f"函数 {node.name} 参数个数不对：{e}") from e
    raise ValueError(f"无法求值的节点：{node!r}")


def evaluate(parsed: Union[ParsedExpression, str], data: pd.DataFrame) -> pd.Series:
    """表达式在 data 上求值，返回与 data 等长的 Series"""
    parsed = parsed if isinstance(parsed, ParsedExpression) else parse_dsl(parsed)
    result = parsed.evaluate(data)
    if not isinstance(result, pd.Series):
        result = pd.Series(np.asarray(result), index=data.index)
    return result.astype(float) if result.dtype != bool else result


def parse_dsl(expression: str, context: Optional[DSLContext] = None) -> ParsedExpression:
    """便捷函数：解析 DSL 表达式"""
    return DSLParser().parse(expression, context)


def validate_dsl(parsed: ParsedExpression, context: Optional[DSLContext] = None) -> Tuple[bool, List[str]]:
    """便捷函数：用给定的上下文重新校验已解析的表达式"""
    rechecked = DSLParser().parse(parsed.original, context)
    return rechecked.is_valid, rechecked.errors
