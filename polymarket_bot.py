"""
polymarket_bot.py — Polymarket copy trading + arbitrage bot.

Runs as a separate process with 4 daemon threads:
  1. copy_trading_engine  — mirror top traders' positions (every 5 min)
  2. arbitrage_engine     — multi-outcome & binary arb scanner (every 30s)
  3. monitor_pm_positions — TP/SL/resolution tracking (every 60s)
  4. send_pm_summary      — 4h Telegram portfolio digest
"""

import os
import time
import json
import threading
import datetime

from telegram_bot import send_message
from digest import queue_event
from polymarket_trader import (
    get_trader_positions, get_active_events,
    get_active_markets, get_market_by_id, get_midpoint, get_best_price,
    place_market_order, calculate_binary_arb, calculate_multi_outcome_arb,
    check_book_depth,
)

# ── Market token parsing ──────────────────────────────────────────────────

def _parse_market_tokens(market):
    """
    Extract token IDs from a Gamma API market object.
    Returns list of {"outcome": "Yes"/"No", "token_id": "..."} dicts.
    """
    try:
        token_ids = json.loads(market.get("clobTokenIds", "[]"))
        raw_outcomes = market.get("outcomes", "[]")
        outcomes = json.loads(raw_outcomes) if isinstance(raw_outcomes, str) else raw_outcomes
    except (json.JSONDecodeError, TypeError):
        return []
    return [
        {"outcome": outcomes[i], "token_id": token_ids[i]}
        for i in range(min(len(token_ids), len(outcomes)))
        if token_ids[i]
    ]

def _get_yes_token(market):
    """Return the YES token_id for a market, or None."""
    for t in _parse_market_tokens(market):
        if t["outcome"].lower() == "yes":
            return t["token_id"]
    return None

# ── File paths ────────────────────────────────────────────────────────────

BASE_DIR       = os.path.dirname(os.path.abspath(__file__))
POSITIONS_FILE = os.path.join(BASE_DIR, "polymarket_positions.json")
TRADE_LOG_FILE = os.path.join(BASE_DIR, "polymarket_trade_log.json")
CONFIG_FILE    = os.path.join(BASE_DIR, "polymarket_config.json")

# ── Default config ────────────────────────────────────────────────────────

DEFAULT_CONFIG = {
    "copy_enabled":        True,
    "arb_enabled":         False,
    "copy_amount_usdc":    5.0,
    "max_positions":       20,
    "copy_poll_secs":      300,     # 5 min
    "arb_poll_secs":       30,
    "monitor_poll_secs":   60,
    "summary_interval_secs": 14400, # 4h
    "tp_pct":              0.30,    # +30%
    "sl_pct":              0.25,    # -25%
    "min_arb_spread":      0.02,    # $0.02
    "arb_cooldown_secs":   600,     # 10 min per market
    "tracked_traders":     [],
    "blacklisted_markets": [],
}

# ── Config I/O ────────────────────────────────────────────────────────────

def load_config():
    try:
        with open(CONFIG_FILE) as f:
            cfg = json.load(f)
        for k, v in DEFAULT_CONFIG.items():
            cfg.setdefault(k, v)
        return cfg
    except Exception:
        save_config(DEFAULT_CONFIG)
        return dict(DEFAULT_CONFIG)

def save_config(cfg):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)

# ── Position I/O ──────────────────────────────────────────────────────────

def load_pm_positions():
    try:
        with open(POSITIONS_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def save_pm_positions(positions):
    with open(POSITIONS_FILE, "w") as f:
        json.dump(positions, f, indent=2)

def log_pm_trade(entry):
    try:
        with open(TRADE_LOG_FILE) as f:
            log = json.load(f)
    except Exception:
        log = []
    entry["timestamp"] = datetime.datetime.now().isoformat()
    log.append(entry)
    with open(TRADE_LOG_FILE, "w") as f:
        json.dump(log, f, indent=2)

# ── Thread 1: Copy Trading Engine ─────────────────────────────────────────

_prev_snapshots = {}   # address -> {condition_id: size}

def copy_trading_engine():
    print("PM Copy: engine started.")
    time.sleep(10)

    while True:
        cfg = load_config()
        if not cfg["copy_enabled"]:
            time.sleep(cfg["copy_poll_secs"])
            continue

        try:
            traders = cfg["tracked_traders"]
            if not traders:
                print("PM Copy: no tracked_traders configured — add addresses to polymarket_config.json")
                time.sleep(cfg["copy_poll_secs"])
                continue

            positions = load_pm_positions()

            for address in traders:
                if not address:
                    continue
                try:
                    current = get_trader_positions(address)

                    # Build snapshot: {condition_id: total_size}
                    snap = {}
                    for p in current:
                        cid  = p.get("conditionId", p.get("condition_id", ""))
                        size = float(p.get("size", 0))
                        if cid and size > 0:
                            snap[cid] = snap.get(cid, 0) + size

                    # First run: just snapshot, don't trade
                    if address not in _prev_snapshots:
                        _prev_snapshots[address] = snap
                        print(f"PM Copy: snapshot {address[:10]}... ({len(snap)} positions)")
                        continue

                    prev = _prev_snapshots.get(address, {})

                    # Detect new positions or size increases
                    new_count = sum(1 for cid, size in snap.items() if size > prev.get(cid, 0))
                    if new_count > 0:
                        print(f"PM Copy: {address[:10]}... has {new_count} new/increased position(s)")

                    for cid, size in snap.items():
                        if size <= prev.get(cid, 0):
                            continue

                        # Guards
                        if cid in cfg["blacklisted_markets"]:
                            continue
                        if len(positions) >= cfg["max_positions"]:
                            print(f"PM Copy: max positions ({cfg['max_positions']}) reached")
                            break
                        if any(p["condition_id"] == cid and p["strategy"] == "copy"
                               for p in positions):
                            continue

                        # Fetch market info
                        market = get_market_by_id(cid)
                        if not market:
                            continue
                        if market.get("closed") or market.get("resolved"):
                            continue

                        # Find the YES token
                        token_id = _get_yes_token(market)
                        if not token_id:
                            continue

                        # Place copy trade
                        try:
                            resp        = place_market_order(token_id, cfg["copy_amount_usdc"], "BUY")
                            entry_price = get_midpoint(token_id)

                            pos = {
                                "condition_id": cid,
                                "token_id":     token_id,
                                "strategy":     "copy",
                                "side":         "BUY",
                                "amount_usdc":  cfg["copy_amount_usdc"],
                                "entry_price":  entry_price,
                                "question":     market.get("question", "")[:100],
                                "copied_from":  address[:10] + "...",
                                "opened_at":    datetime.datetime.now().isoformat(),
                                "order_resp":   str(resp)[:200],
                            }
                            positions.append(pos)
                            save_pm_positions(positions)
                            log_pm_trade({**pos, "action": "copy_buy"})

                            queue_event(
                                f"PM Copy BUY {market.get('question', cid)[:60]} "
                                f"@ ${entry_price:.2f} (${cfg['copy_amount_usdc']})"
                            )
                            print(f"PM Copy: bought {cid} @ {entry_price:.2f}")

                        except Exception as e:
                            print(f"PM Copy: order failed for {cid}: {e}")

                    _prev_snapshots[address] = snap

                except Exception as e:
                    print(f"PM Copy: error polling {address[:10]}...: {e}")

        except Exception as e:
            print(f"PM Copy: engine error: {e}")

        time.sleep(cfg["copy_poll_secs"])

# ── Thread 2: Arbitrage Engine ────────────────────────────────────────────

_arb_cooldowns = {}   # condition_id/event_id -> last_arb_timestamp

def arbitrage_engine():
    print("PM Arb: engine started.")
    time.sleep(20)

    while True:
        cfg = load_config()
        if not cfg["arb_enabled"]:
            time.sleep(cfg["arb_poll_secs"])
            continue

        now       = time.time()
        positions = load_pm_positions()

        # ── Phase 1: Multi-outcome events (3+ outcomes) ──────────────────
        try:
            events = get_active_events(limit=50)
            for event in events:
                markets = event.get("markets", [])
                if len(markets) < 3:
                    continue

                event_id = event.get("id", "")
                if now - _arb_cooldowns.get(event_id, 0) < cfg["arb_cooldown_secs"]:
                    continue

                # Collect YES tokens for all outcomes
                token_ids = []
                for m in markets:
                    yes_tid = _get_yes_token(m)
                    if yes_tid:
                        token_ids.append(yes_tid)

                if len(token_ids) < 3:
                    continue

                arb = calculate_multi_outcome_arb(token_ids, cfg["min_arb_spread"])
                if not arb:
                    continue

                # Verify depth on all legs
                all_liquid = all(
                    check_book_depth(tid, "buy", min_size=5.0)
                    for tid in token_ids
                )
                if not all_liquid:
                    continue

                # Execute: buy all legs with FOK
                spread  = arb["spread"]
                per_leg = round(cfg["copy_amount_usdc"] / len(token_ids), 2)
                success = True
                legs    = []

                for tid in token_ids:
                    try:
                        resp = place_market_order(tid, per_leg, "BUY")
                        legs.append({"token_id": tid, "amount": per_leg})
                    except Exception as e:
                        print(f"PM Arb: multi-leg failed for {tid}: {e}")
                        success = False
                        break

                if success and legs:
                    pos = {
                        "condition_id": event_id,
                        "token_ids":    token_ids,
                        "strategy":     "arb_multi",
                        "spread":       spread,
                        "amount_usdc":  per_leg * len(token_ids),
                        "legs":         len(token_ids),
                        "question":     event.get("title", event_id)[:100],
                        "opened_at":    datetime.datetime.now().isoformat(),
                    }
                    positions.append(pos)
                    save_pm_positions(positions)
                    log_pm_trade({**pos, "action": "arb_multi_buy"})

                    queue_event(
                        f"PM Multi-Arb {event.get('title', '')[:50]} "
                        f"| Spread: ${spread:.3f} | {len(token_ids)} legs"
                    )
                    print(f"PM Arb: multi-outcome on {event_id}, spread ${spread:.3f}")

                _arb_cooldowns[event_id] = now

        except Exception as e:
            print(f"PM Arb: multi-outcome scan error: {e}")

        # ── Phase 2: Binary market arb (YES + NO < $1) ───────────────────
        try:
            markets = get_active_markets(limit=100)
            for m in markets:
                cid = m.get("conditionId", m.get("condition_id", ""))
                if not cid:
                    continue
                if now - _arb_cooldowns.get(cid, 0) < cfg["arb_cooldown_secs"]:
                    continue

                parsed = _parse_market_tokens(m)
                yes_tid = next((t["token_id"] for t in parsed if t["outcome"].lower() == "yes"), None)
                no_tid  = next((t["token_id"] for t in parsed if t["outcome"].lower() == "no"), None)
                if not yes_tid or not no_tid:
                    continue

                arb = calculate_binary_arb(yes_tid, no_tid, cfg["min_arb_spread"])
                if not arb:
                    continue

                # Verify depth on both sides
                if not check_book_depth(yes_tid, "buy", min_size=5.0):
                    continue
                if not check_book_depth(no_tid, "buy", min_size=5.0):
                    continue

                half = round(cfg["copy_amount_usdc"] / 2, 2)
                try:
                    place_market_order(yes_tid, half, "BUY")
                    place_market_order(no_tid, half, "BUY")

                    pos = {
                        "condition_id": cid,
                        "token_ids":    [yes_tid, no_tid],
                        "strategy":     "arb_binary",
                        "spread":       arb["spread"],
                        "amount_usdc":  cfg["copy_amount_usdc"],
                        "yes_price":    arb["yes_price"],
                        "no_price":     arb["no_price"],
                        "question":     m.get("question", cid)[:100],
                        "opened_at":    datetime.datetime.now().isoformat(),
                    }
                    positions.append(pos)
                    save_pm_positions(positions)
                    log_pm_trade({**pos, "action": "arb_binary_buy"})

                    queue_event(
                        f"PM Binary Arb {m.get('question', '')[:50]} "
                        f"| Spread: ${arb['spread']:.3f}"
                    )
                    print(f"PM Arb: binary on {cid}, spread ${arb['spread']:.3f}")

                except Exception as e:
                    print(f"PM Arb: binary order failed for {cid}: {e}")

                _arb_cooldowns[cid] = now

        except Exception as e:
            print(f"PM Arb: binary scan error: {e}")

        time.sleep(cfg["arb_poll_secs"])

# ── Thread 3: Position Monitor ────────────────────────────────────────────

def monitor_pm_positions():
    print("PM Monitor: started.")

    while True:
        cfg = load_config()
        time.sleep(cfg["monitor_poll_secs"])

        positions = load_pm_positions()
        if not positions:
            continue

        remaining = []
        for pos in positions:
            strategy = pos.get("strategy", "")

            try:
                # ── Arb positions: wait for resolution ────────────────────
                if strategy.startswith("arb_"):
                    market = get_market_by_id(pos["condition_id"])
                    if market and market.get("resolved"):
                        pnl = pos.get("spread", 0) * pos.get("amount_usdc", 0)
                        queue_event(
                            f"PM Arb Resolved {pos.get('question', '')[:50]} "
                            f"| Profit: ~${pnl:.2f}"
                        )
                        log_pm_trade({
                            "condition_id": pos["condition_id"],
                            "strategy":     strategy,
                            "action":       "resolved",
                            "pnl_estimate": pnl,
                        })
                        print(f"PM Monitor: arb {pos['condition_id']} resolved, est profit ${pnl:.2f}")
                        continue   # drop from remaining
                    remaining.append(pos)
                    continue

                # ── Copy positions: track price, TP/SL, resolution ────────
                if strategy == "copy":
                    token_id    = pos.get("token_id", "")
                    entry_price = pos.get("entry_price", 0)
                    if not token_id or entry_price <= 0:
                        remaining.append(pos)
                        continue

                    # Check resolution
                    market = get_market_by_id(pos["condition_id"])
                    if market and market.get("resolved"):
                        current = get_midpoint(token_id)
                        pnl_pct = (current - entry_price) / entry_price * 100 if entry_price > 0 else 0
                        pnl_usd = pos.get("amount_usdc", 0) * pnl_pct / 100
                        sign    = "+" if pnl_usd >= 0 else ""
                        queue_event(
                            f"PM Resolved {pos.get('question', '')[:50]} "
                            f"| P&L: {sign}${pnl_usd:.2f} ({sign}{pnl_pct:.1f}%)"
                        )
                        log_pm_trade({
                            "condition_id": pos["condition_id"],
                            "strategy":     "copy",
                            "action":       "resolved",
                            "pnl_usd":      round(pnl_usd, 2),
                            "pnl_pct":      round(pnl_pct, 2),
                        })
                        continue

                    current = get_midpoint(token_id)
                    if current <= 0:
                        remaining.append(pos)
                        continue

                    pnl_pct = (current - entry_price) / entry_price * 100

                    # TP at +30%
                    if pnl_pct >= cfg["tp_pct"] * 100:
                        try:
                            size = pos.get("amount_usdc", 0) / entry_price
                            place_market_order(token_id, size * current * 0.98, "SELL")
                            queue_event(
                                f"PM TP {pos.get('question', '')[:50]} "
                                f"| +{pnl_pct:.1f}%"
                            )
                            log_pm_trade({
                                "condition_id": pos["condition_id"],
                                "strategy":     "copy",
                                "action":       "tp_sell",
                                "pnl_pct":      round(pnl_pct, 2),
                            })
                            print(f"PM Monitor: TP hit for {pos['condition_id']} at +{pnl_pct:.1f}%")
                            continue
                        except Exception as e:
                            print(f"PM Monitor: TP sell failed: {e}")

                    # SL at -25%
                    if pnl_pct <= -cfg["sl_pct"] * 100:
                        try:
                            size = pos.get("amount_usdc", 0) / entry_price
                            place_market_order(token_id, size * current * 0.98, "SELL")
                            queue_event(
                                f"PM SL {pos.get('question', '')[:50]} "
                                f"| {pnl_pct:.1f}%"
                            )
                            log_pm_trade({
                                "condition_id": pos["condition_id"],
                                "strategy":     "copy",
                                "action":       "sl_sell",
                                "pnl_pct":      round(pnl_pct, 2),
                            })
                            print(f"PM Monitor: SL hit for {pos['condition_id']} at {pnl_pct:.1f}%")
                            continue
                        except Exception as e:
                            print(f"PM Monitor: SL sell failed: {e}")

                    remaining.append(pos)
                    continue

                # Unknown strategy — keep
                remaining.append(pos)

            except Exception as e:
                print(f"PM Monitor: error checking {pos.get('condition_id', '?')}: {e}")
                remaining.append(pos)

        save_pm_positions(remaining)

# ── Thread 4: Telegram Summary ────────────────────────────────────────────

def send_pm_summary():
    while True:
        cfg = load_config()
        time.sleep(cfg["summary_interval_secs"])

        try:
            now_str   = datetime.datetime.now().strftime("%H:%M")
            positions = load_pm_positions()

            lines = [f"Polymarket Report — {now_str}\n"]

            if not positions:
                lines.append("No open positions")
            else:
                copy_pos = [p for p in positions if p.get("strategy") == "copy"]
                arb_pos  = [p for p in positions if p.get("strategy", "").startswith("arb_")]

                if copy_pos:
                    lines.append(f"Copy Trading ({len(copy_pos)}):")
                    for p in copy_pos:
                        try:
                            current = get_midpoint(p.get("token_id", ""))
                            entry   = p.get("entry_price", 0)
                            pnl_pct = (current - entry) / entry * 100 if entry > 0 else 0
                            sign    = "+" if pnl_pct >= 0 else ""
                            lines.append(
                                f"  {p.get('question', '?')[:40]}\n"
                                f"    ${entry:.2f} -> ${current:.2f} ({sign}{pnl_pct:.1f}%)"
                            )
                        except Exception:
                            lines.append(f"  {p.get('question', '?')[:40]} — price error")

                if arb_pos:
                    lines.append(f"\nArbitrage ({len(arb_pos)}):")
                    for p in arb_pos:
                        spread = p.get("spread", 0)
                        lines.append(
                            f"  {p.get('question', '?')[:40]}\n"
                            f"    Spread: ${spread:.3f} | ${p.get('amount_usdc', 0):.2f} invested"
                        )

                lines.append(f"\nTotal: {len(positions)} position(s)")

            # Config status
            lines.append(
                f"\nCopy: {'ON' if cfg['copy_enabled'] else 'OFF'} "
                f"| Arb: {'ON' if cfg['arb_enabled'] else 'OFF'}"
            )
            lines.append(f"Tracking: {len(cfg.get('tracked_traders', []))} traders")

            send_message("\n".join(lines))
            print("PM Summary: 4h summary sent.")

        except Exception as e:
            print(f"PM Summary: error: {e}")

# ── Entry point ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Polymarket Bot starting...")

    # Ensure config exists
    load_config()

    # Ensure data files exist
    if not os.path.exists(POSITIONS_FILE):
        save_pm_positions([])
    if not os.path.exists(TRADE_LOG_FILE):
        with open(TRADE_LOG_FILE, "w") as f:
            json.dump([], f)

    threading.Thread(target=copy_trading_engine,  daemon=True).start()
    threading.Thread(target=arbitrage_engine,      daemon=True).start()
    threading.Thread(target=monitor_pm_positions,  daemon=True).start()
    threading.Thread(target=send_pm_summary,       daemon=True).start()

    print("Polymarket Bot ready — all threads running.")

    # Keep main thread alive
    while True:
        time.sleep(60)
