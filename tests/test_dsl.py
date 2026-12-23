import numpy as np
import pandas as pd
import pytest

from src.core.dsl_parser import (
    DSLContext,
    NaturalLanguageDSLParser,
    evaluate,
    list_functions,
    parse_dsl,
    validate_dsl,
)

DATA = pd.DataFrame({"close": [10, 11, 12, 11, 13, 15, 14, 16, 17, 18.0],
                     "open": [9, 10, 12, 12, 12, 14, 15, 15, 16, 17.0]})


@pytest.mark.parametrize("expr", ["close.pct_change() > 0.05", "rsi(close, 14)", "close / open", "close - close.shift(20)",
                                  "MA(close, 5)", "close / open > 1.01 and close > ma(close, 3)"])
def test_valid_expressions(expr):
    assert parse_dsl(expr).is_valid, parse_dsl(expr).errors


@pytest.mark.parametrize("expr", ["12close", "a +", "(close + 1", "今天天气不错啊", "import os"])
def test_invalid_expressions_are_rejected(expr):
    parsed = parse_dsl(expr)
    assert not parsed.is_valid and parsed.errors


def test_unknown_function_rejected():
    assert "未实现的函数" in parse_dsl("foo(close)").errors[0]


def test_context_checks_variables():
    p = parse_dsl("close / open")
    assert p.is_valid
    assert not parse_dsl("close / open", DSLContext({"close": ""})).is_valid
    assert validate_dsl(p, DSLContext({"close": "", "open": ""})) == (True, [])
    assert validate_dsl(p, DSLContext({"close": ""})) == (False, ["未知变量：open"])


def test_evaluate_matches_hand_calculation():
    assert evaluate("close / open", DATA).round(4).tolist() == [1.1111, 1.1, 1.0, 0.9167, 1.0833,
                                                             1.0714, 0.9333, 1.0667, 1.0625, 1.0588]
    assert evaluate("close.pct_change() > 0.05", DATA).tolist() == [False, True, True, False, True, True, False, True, True, True]
    assert np.isnan(evaluate("ma(close, 5)", DATA).iloc[4 - 1])
    assert evaluate("ma(close, 5)", DATA).iloc[4] == pytest.approx((10 + 11 + 12 + 11 + 13) / 5)
    assert evaluate("close.shift(1)", DATA).iloc[1] == 10.0
    assert np.isnan(evaluate("rsi(close, 14)", DATA).iloc[-1])  # 数据不足 14 行时为缺失值


def test_evaluate_missing_variable_raises():
    with pytest.raises(ValueError):
        evaluate("close / open", DATA.drop(columns=["open"]))
    with pytest.raises(ValueError):
        parse_dsl("a +").evaluate(DATA)


def test_expression_is_normalised_from_ast():
    assert parse_dsl("MA( close,5 )").expression == "ma(close, 5)"
    assert parse_dsl("close.pct_change()").expression == "close.pct_change()"


def test_natural_language_combines_all_terms():
    nl = NaturalLanguageDSLParser()
    parsed = nl.parse("动量 + 波动率")
    assert parsed.is_valid and "close.shift(20)" in parsed.expression and "rolling_std(20)" in parsed.expression
    assert nl.parse("MACD、动量").is_valid
    bad = nl.parse("动量 + 布隆")
    assert not bad.is_valid and "布隆" in bad.errors[0]
    assert not nl.parse("今天天气不错").is_valid
    assert not nl.parse("").is_valid


def test_registered_functions_are_listed():
    assert {"shift", "pct_change", "rsi", "ma"} <= set(list_functions())
