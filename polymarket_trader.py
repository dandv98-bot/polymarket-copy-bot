"""
polymarket_trader.py — Polymarket API wrapper for copy trading & arbitrage.

Public data (positions, markets, CLOB prices) — no auth.
Trading (order placement) — requires POLYGON_PRIVATE_KEY + POLYMARKET_PROXY_ADDRESS.
"""

import os
import requests

GAMMA_API = "https://gamma-api.polymarket.com"
CLOB_API  = "https://clob.polymarket.com"
DATA_API  = "https://data-api.polymarket.com"

POLYGON_PRIVATE_KEY   = os.environ.get("POLYGON_PRIVATE_KEY", "")
POLYMARKET_PROXY_ADDR = os.environ.get("POLYMARKET_PROXY_ADDRESS", "")

_clob_client = None

# ── Authenticated CLOB client (lazy singleton) ───────────────────────────

def _get_client():
    """Lazy singleton — derives API creds on first use."""
    global _clob_client
    if _clob_client is None:
        from py_clob_client.client import ClobClient
        _clob_client = ClobClient(
            CLOB_API,
            key=POLYGON_PRIVATE_KEY,
            chain_id=137,
            signature_type=1,   # POLY_PROXY — trades via proxy wallet
            funder=POLYMARKET_PROXY_ADDR,
        )
        creds = _clob_client.derive_api_key()
        _clob_client.set_api_creds(creds)
    return _clob_client

# ── Public data (no auth) ────────────────────────────────────────────────

def get_top_traders(addresses):
    """
    Fetch position count for a list of known trader addresses.
    No bulk leaderboard API exists — use tracked_traders from config.
    """
    results = []
    for addr in addresses:
        try:
            positions = get_trader_positions(addr)
            results.append({
                "address": addr,
                "open_positions": len(positions),
                "total_size": sum(float(p.get("size", 0)) for p in positions),
            })
        except Exception:
            results.append({"address": addr, "open_positions": 0, "total_size": 0})
    return results

def get_trader_positions(address):
    """Get any wallet's open positions (public)."""
    resp = requests.get(f"{DATA_API}/positions", params={
        "user": address.lower(),
    }, timeout=10)
    resp.raise_for_status()
    return resp.json()

def get_active_markets(limit=100):
    """Active prediction markets from Gamma API."""
    resp = requests.get(f"{GAMMA_API}/markets", params={
        "limit": limit,
        "active": "true",
        "closed": "false",
    }, timeout=10)
    resp.raise_for_status()
    return resp.json()

def get_active_events(limit=50):
    """Active events (groups of related markets)."""
    resp = requests.get(f"{GAMMA_API}/events", params={
        "limit": limit,
        "active": "true",
        "closed": "false",
    }, timeout=10)
    resp.raise_for_status()
    return resp.json()

def get_market_by_id(condition_id):
    """Single market details by condition ID."""
    resp = requests.get(f"{GAMMA_API}/markets", params={
        "condition_id": condition_id,
    }, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, list):
        return data[0] if data else None
    return data

def get_midpoint(token_id):
    """CLOB midpoint price for a token."""
    resp = requests.get(f"{CLOB_API}/midpoint", params={
        "token_id": token_id,
    }, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    return float(data.get("mid", 0))

def get_best_price(token_id, side="buy"):
    """Best available price for a side (buy/sell)."""
    resp = requests.get(f"{CLOB_API}/price", params={
        "token_id": token_id,
        "side": side,
    }, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    return float(data.get("price", 0))

def get_book(token_id):
    """Full order book for a token."""
    resp = requests.get(f"{CLOB_API}/book", params={
        "token_id": token_id,
    }, timeout=10)
    resp.raise_for_status()
    return resp.json()

# ── Trading (auth required) ──────────────────────────────────────────────

def place_market_order(token_id, amount_usdc, side="BUY"):
    """FOK market order for a given USDC amount."""
    from py_clob_client.clob_types import MarketOrderArgs

    client = _get_client()
    price  = get_best_price(token_id, side.lower())
    if price <= 0:
        raise Exception(f"No {side} price available for {token_id}")

    order = client.create_market_order(MarketOrderArgs(
        token_id=token_id,
        amount=round(amount_usdc, 2),
        side=side,
        price=price,
    ))
    resp = client.post_order(order, "FOK")
    return resp

def place_limit_order(token_id, price, size, side="BUY"):
    """GTC limit order."""
    from py_clob_client.clob_types import OrderArgs

    client = _get_client()
    signed_order = client.create_order(OrderArgs(
        token_id=token_id,
        price=price,
        size=size,
        side=side,
    ))
    resp = client.post_order(signed_order, "GTC")
    return resp

def cancel_order(order_id):
    return _get_client().cancel(order_id)

def cancel_all_orders():
    return _get_client().cancel_all()

def get_my_orders():
    return _get_client().get_orders()

def get_my_trades():
    return _get_client().get_trades()

# ── Arb helpers ──────────────────────────────────────────────────────────

def calculate_binary_arb(yes_token, no_token, min_spread=0.02):
    """
    Check if YES + NO < $1.00 for a binary market.
    Returns dict with spread/prices if arb exists, else None.
    """
    yes_price = get_best_price(yes_token, "buy")
    no_price  = get_best_price(no_token, "buy")
    total     = yes_price + no_price
    spread    = round(1.0 - total, 4)

    if spread >= min_spread and yes_price > 0 and no_price > 0:
        return {"spread": spread, "yes_price": yes_price, "no_price": no_price}
    return None

def calculate_multi_outcome_arb(token_ids, min_spread=0.02):
    """
    Check if all YES prices for a multi-outcome event sum < $1.00.
    Returns dict with spread/prices if arb exists, else None.
    """
    prices = {}
    total  = 0.0
    for tid in token_ids:
        p = get_best_price(tid, "buy")
        if p <= 0:
            return None
        prices[tid] = p
        total += p

    spread = round(1.0 - total, 4)
    if spread >= min_spread:
        return {"spread": spread, "prices": prices, "total": total}
    return None

def check_book_depth(token_id, side="buy", min_size=10.0):
    """
    Verify enough liquidity at the best price level.
    Returns dict with price/size if sufficient, else None.
    """
    book   = get_book(token_id)
    levels = book.get("asks" if side == "buy" else "bids", [])
    if not levels:
        return None

    best  = levels[0]
    size  = float(best.get("size", 0))
    price = float(best.get("price", 0))

    if size >= min_size and price > 0:
        return {"price": price, "size": size}
    return None
