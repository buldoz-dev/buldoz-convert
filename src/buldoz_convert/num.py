"""Terraform numbers (cty): arbitrary-precision binary floats.

cty holds a number as a Go ``big.Float``: a literal is parsed with a 512-bit
mantissa, arithmetic rounds to the larger precision of its operands (to
nearest, ties to even), and a number prints as the shortest decimal that
reads back to the same float at its precision (``Text('f', -1)``). So
``1/3`` prints with 155 digits and ``0.1 + 0.2`` prints ``0.3``. Functions
computed on float64 (``pow``, ``log``) give 53-bit numbers, which print with
float64's shortest digits (``pow(2, 100)`` = ``1267650600228229400000000000000``).

Here a number is an ``int`` when whole (exact), else a ``Fraction`` holding
the rounded binary float exactly; ``F53`` marks a float64-derived one.
"""

from __future__ import annotations

import math
from fractions import Fraction

__all__ = ["F53", "PREC", "Number", "add", "div", "format_number", "from_float", "is_number", "mod", "mul",
           "neg", "normalize", "parse", "sub"]

PREC = 512


class F53(Fraction):
    """A number computed on float64 (53-bit mantissa)."""


Number = int | Fraction


def is_number(v: object) -> bool:
    return isinstance(v, int | Fraction) and not isinstance(v, bool)


def _prec(*xs: Number) -> int:
    return 53 if all(isinstance(x, F53) for x in xs) else PREC


def _decompose(v: Fraction, prec: int) -> tuple[int, int, int]:
    """|v| ≈ m · 2**e with 2**(prec-1) ≤ m < 2**prec, rounded to nearest even; and the sign."""
    sign = -1 if v < 0 else 1
    n, d = abs(v.numerator), v.denominator
    e = n.bit_length() - d.bit_length() - prec
    while True:
        num, den = (n, d << e) if e >= 0 else (n << -e, d)
        q, r = divmod(num, den)
        if q >= 1 << prec:
            e += 1
            continue
        if q < 1 << (prec - 1):
            e -= 1
            continue
        break
    if 2 * r > den or (2 * r == den and q & 1):
        q += 1
        if q == 1 << prec:
            q >>= 1
            e += 1
    return q, e, sign


def round_to(v: Fraction | int, prec: int = PREC) -> Number:
    """``v`` rounded to a ``prec``-bit mantissa; whole results as ``int``."""
    if isinstance(v, int) or v.denominator == 1:
        i = int(v)
        if i == 0 or abs(i).bit_length() <= prec:
            return F53(i) if prec == 53 else i
    if v == 0:
        return 0
    m, e, sign = _decompose(Fraction(v), prec)
    value = Fraction(sign * m * (1 << e)) if e >= 0 else Fraction(sign * m, 1 << -e)
    if prec == 53:
        return F53(value)
    return normalize(value)


def normalize(v: Number) -> Number:
    if isinstance(v, Fraction) and not isinstance(v, F53) and v.denominator == 1:
        return int(v)
    return v


def from_float(f: float) -> Number:
    """A float64 result (math.pow, math.log): its exact value, marked F53."""
    if math.isinf(f) or math.isnan(f):
        raise ArithmeticError("the result is not a finite number")
    return F53(Fraction(f))


def parse(text: str) -> Number:
    """A decimal number literal, rounded to 512 bits (cty.ParseNumberVal)."""
    text = text.strip()
    try:
        if text.lstrip("+-").isdigit():
            return round_to(int(text))
        return round_to(Fraction(text))
    except (ValueError, ZeroDivisionError):
        raise ValueError(f"{text!r} is not a number") from None


def add(a: Number, b: Number) -> Number:
    return round_to(Fraction(a) + Fraction(b), _prec(a, b))


def sub(a: Number, b: Number) -> Number:
    return round_to(Fraction(a) - Fraction(b), _prec(a, b))


def mul(a: Number, b: Number) -> Number:
    return round_to(Fraction(a) * Fraction(b), _prec(a, b))


def div(a: Number, b: Number) -> Number:
    if b == 0:
        raise ZeroDivisionError("Can't divide by zero")
    return round_to(Fraction(a) / Fraction(b), _prec(a, b))


def mod(a: Number, b: Number) -> Number:
    """cty's Modulo: a - b · trunc(a / b), each step rounded."""
    if b == 0:
        raise ZeroDivisionError("Can't use modulo by zero")
    q = div(a, b)
    t = math.trunc(Fraction(q))
    return sub(a, mul(b, t))


def neg(a: Number) -> Number:
    return F53(-a) if isinstance(a, F53) else normalize(-Fraction(a)) if isinstance(a, Fraction) else -a


def _shortest(v: Fraction, prec: int) -> Fraction:
    """The shortest decimal reading back to ``v`` at ``prec`` bits (Go roundShortest)."""
    m, e, _ = _decompose(v, prec)
    half = Fraction(1 << e, 2) if e >= 0 else Fraction(1, 1 << (1 - e))
    exact = abs(v)
    lower, upper = exact - half, exact + half
    inclusive = m % 2 == 0
    # decimal exponent of the leading digit
    exp10 = len(str(exact.numerator // exact.denominator)) - 1 if exact >= 1 else -1
    if exact < 1:
        probe = exact
        while probe < Fraction(1, 10):
            probe *= 10
            exp10 -= 1
    for digits in range(1, 200):
        shift = digits - 1 - exp10
        scaled = exact * Fraction(10) ** shift
        r = round(scaled)  # Fraction rounds half to even
        cand = Fraction(r) / Fraction(10) ** shift
        if (lower < cand < upper) or (inclusive and (cand == lower or cand == upper)):
            return cand
    return exact


def format_number(v: Number) -> str:
    """cty's spelling of a number (``big.Float.Text('f', -1)``)."""
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    prec = 53 if isinstance(v, F53) else PREC
    if v == 0:
        return "0"
    if v.denominator == 1 and abs(v.numerator).bit_length() <= prec:
        return str(v.numerator)
    d = _shortest(Fraction(v), prec)
    sign = "-" if v < 0 else ""
    if d.denominator == 1:
        return sign + str(d.numerator)
    k = 1  # d = n / 10**k exactly, for the smallest k
    while (d * 10**k).denominator != 1:
        k += 1
    n = abs((d * 10**k).numerator)
    s = str(n).rjust(k + 1, "0")
    return sign + s[:-k] + "." + s[-k:]
