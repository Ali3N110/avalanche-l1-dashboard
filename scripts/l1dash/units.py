"""Unit conversions. Integers stay integers until the final division so large sums do not lose precision.

P-Chain amounts are in nAVAX (1 AVAX = 1e9 nAVAX). C-Chain amounts are in wei (1 AVAX = 1e18 wei).
C-Chain gas prices are quoted in nAVAX (= gwei, 1e9 wei).
"""
from decimal import Decimal

NAVAX_PER_AVAX = 10 ** 9
WEI_PER_AVAX = 10 ** 18
WEI_PER_NAVAX = 10 ** 9


def hex_to_int(h):
    if isinstance(h, int):
        return h
    if not isinstance(h, str) or not h.startswith("0x"):
        raise ValueError(f"not a hex quantity: {h!r}")
    return int(h, 16)


def navax_to_avax(n):
    """nAVAX (int, str or float) to AVAX float."""
    if isinstance(n, float):
        return n / NAVAX_PER_AVAX
    return float(Decimal(int(n)) / NAVAX_PER_AVAX)


def wei_to_avax(w):
    if isinstance(w, str) and w.startswith("0x"):
        w = int(w, 16)
    return float(Decimal(int(w)) / WEI_PER_AVAX)


def wei_to_navax(w):
    if isinstance(w, str) and w.startswith("0x"):
        w = int(w, 16)
    return float(Decimal(int(w)) / WEI_PER_NAVAX)


def token_amount(raw, decimals):
    """Raw ERC-20 integer amount (int or hex) to a float in whole tokens."""
    if decimals < 0 or decimals > 36:
        raise ValueError("bad decimals")
    if isinstance(raw, str):
        raw = int(raw, 16) if raw.startswith("0x") else int(raw)
    return float(Decimal(raw) / (Decimal(10) ** decimals))
