# Polymarket Copy Trading & Arbitrage Bot

A Python bot that mirrors trades from top Polymarket traders and scans for arbitrage opportunities in prediction markets.

## Strategies

### Copy Trading
- Tracks a configurable list of whale wallet addresses
- Polls their positions every 5 minutes via Polymarket's public Data API
- Detects new positions or size increases and mirrors them with configurable USDC amounts
- Auto-exits at +30% take profit or -25% stop loss
- Skips resolved/blacklisted markets, respects position cap

### Arbitrage (experimental)
- **Multi-outcome**: Scans events with 3+ outcomes — buys all YES tokens when their sum < $1.00
- **Binary**: Finds markets where YES + NO prices sum to less than $1.00
- Verifies order book depth before executing
- FOK (Fill-or-Kill) orders only — no partial fill risk
- 10-minute cooldown per market to avoid repeated attempts

## Architecture

4 daemon threads running in a single process:

| Thread | Interval | Purpose |
|--------|----------|---------|
| Copy Trading Engine | 5 min | Poll whale positions, mirror new entries |
| Arbitrage Engine | 30s | Scan for mispriced markets |
| Position Monitor | 60s | Check TP/SL/resolution on open positions |
| Telegram Summary | 4h | Send portfolio digest via Telegram |

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Get your Polymarket credentials

- Log in to [Polymarket](https://polymarket.com)
- Go to **Cash** → three dots → **Export Private Key**
- Your proxy wallet address is visible in your Polymarket profile

### 3. Configure environment

```bash
cp .env.example .env
# Edit .env with your private key and proxy address
```

### 4. Configure tracked traders

```bash
cp config.example.json polymarket_config.json
# Edit polymarket_config.json — add wallet addresses to tracked_traders
```

Find active traders by browsing Polymarket leaderboards and copying their wallet addresses.

### 5. Approve USDC.e for Polymarket

Your proxy wallet needs USDC.e (bridged USDC on Polygon) approved for Polymarket's exchange contracts. This is a one-time on-chain transaction — do it via the Polymarket UI by making any small trade first.

### 6. Run

```bash
chmod +x start.sh
./start.sh
```

Or run directly:

```bash
source .env && python3 -u polymarket_bot.py
```

### 7. Telegram notifications (optional)

Create a Telegram bot via [@BotFather](https://t.me/BotFather) and add the token + chat ID to `.env`. Run `python3 telegram_bot.py` to discover your chat ID.

## Configuration

Edit `polymarket_config.json` at runtime — changes are picked up on the next poll cycle:

| Key | Default | Description |
|-----|---------|-------------|
| `copy_enabled` | `true` | Enable/disable copy trading |
| `arb_enabled` | `false` | Enable/disable arbitrage scanner |
| `copy_amount_usdc` | `5.0` | USDC per copy trade |
| `max_positions` | `20` | Position cap |
| `tp_pct` | `0.30` | Take profit threshold (+30%) |
| `sl_pct` | `0.25` | Stop loss threshold (-25%) |
| `tracked_traders` | `[]` | List of wallet addresses to copy |
| `blacklisted_markets` | `[]` | Condition IDs to skip |

## API Reference

The bot uses three Polymarket APIs (all public except order placement):

- **Gamma API** (`gamma-api.polymarket.com`) — market/event metadata
- **CLOB API** (`clob.polymarket.com`) — order book, prices, order placement
- **Data API** (`data-api.polymarket.com`) — wallet positions and trades

Trading requires [`py-clob-client`](https://github.com/Polymarket/py-clob-client) with a Polygon private key.

## Important Notes

- **USDC.e, not USDC**: Polymarket's CLOB uses bridged USDC.e (`0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174`), not native USDC on Polygon
- **Signature type 1 (POLY_PROXY)**: The bot trades through your Polymarket proxy wallet so positions appear in your dashboard
- **FOK for arb, market orders for copy**: Arbitrage uses Fill-or-Kill to avoid partial fills; copy trading uses standard market orders
- **First-run snapshot**: On first startup, the bot snapshots all whale positions without trading — only new/increased positions after that trigger copies

## Disclaimer

This bot trades real money on Polymarket. Use at your own risk. No guarantees of profit. Always start with small amounts and monitor the logs.
