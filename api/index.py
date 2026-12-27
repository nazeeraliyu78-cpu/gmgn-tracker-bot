import os
import re
import json
import asyncio
import requests
import httpx
from fastapi import FastAPI, Request

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")

TG_HOST = ".".join(["api", "telegram", "org"])
DEX_HOST = ".".join(["api", "dexscreener", "com"])
DEX_IO_HOST = ".".join(["io", "dexscreener", "com"])
RUG_HOST = ".".join(["api", "rugcheck", "xyz"])
PUMP_V1 = ".".join(["frontend-api", "pump", "fun"])
PUMP_V3 = ".".join(["frontend-api-v3", "pump", "fun"])
TELEGRAM_API = f"https://{TG_HOST}/bot{TELEGRAM_TOKEN}"

def extract_ca(text: str) -> str:
    match = re.search(r"[1-9A-HJ-NP-Za-km-z]{32,44}", text)
    return match.group(0) if match else text.strip()

def clean_md(text: str) -> str:
    return str(text).replace("_", "\\_").replace("*", "\\*").replace("`", "")

def format_mc(value):
    if not value:
        return "$0"
    sign = "-" if float(value) < 0 else ""
    value = abs(float(value))
    if value >= 1_000_000:
        return f"{sign}${value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"{sign}${value / 1_000:.1f}K"
    return f"{sign}${value:.0f}"

def _fetch_dexscreener(ca: str):
    try:
        url = f"https://{DEX_HOST}/latest/dex/tokens/{ca}"
        res = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6.0)
        if res.status_code == 200:
            return res.json()
    except Exception:
        pass
    return {}

def _fetch_rugcheck(ca: str):
    try:
        url = f"https://{RUG_HOST}/v1/tokens/{ca}/report"
        res = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6.0)
        if res.status_code == 200:
            return res.json()
    except Exception:
        pass
    return {}

def _fetch_top_traders_dex(pair_address: str):
    if not pair_address:
        return []
    try:
        url = f"https://{DEX_IO_HOST}/dex/log/amm/v2/sol/top-traders/{pair_address}"
        res = requests.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/json",
            },
            timeout=6.0,
        )
        if res.status_code == 200 and res.text.strip():
            data = res.json()
            return data.get("traders") or data.get("data") or (data if isinstance(data, list) else [])
    except Exception:
        pass
    return []

def _fetch_dev_tokens(creator: str):
    if not creator:
        return []
    for host in (PUMP_V3, PUMP_V1):
        try:
            url = f"https://{host}/coins/user-created-coins/{creator}"
            res = requests.get(
                url,
                params={"offset": 0, "limit": 50, "includeNsfw": "true"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=5.0,
            )
            if res.status_code == 200:
                data = res.json()
                coins = data if isinstance(data, list) else (data.get("coins") or [])
                if coins:
                    return coins
        except Exception:
            continue
    return []

def parse_twitter_info(pair: dict, rug: dict):
    socials = (pair.get("info") or {}).get("socials") or []
    websites = (pair.get("info") or {}).get("websites") or []
    tw_url = ""
    for s in socials:
        if s.get("type") == "twitter" and s.get("url"):
            tw_url = s["url"].strip()
            break

    if not tw_url:
        for w in websites:
            u = w.get("url") or ""
            if "x.com" in u or "twitter.com" in u:
                tw_url = u.strip()
                break

    if not tw_url:
        meta_uri = ((rug.get("tokenMeta") or {}).get("uri")) or ""
        if "x.com" in meta_uri or "twitter.com" in meta_uri:
            tw_url = meta_uri.strip()

    if not tw_url:
        return "None", "No X Link Linked"

    if "/search?" in tw_url:
        return "None (Search Link Only)", f"[Open X Search]({tw_url})"

    if "/communities/" in tw_url:
        comm_id = tw_url.rstrip("/").split("/")[-1].split("?")[0]
        return f"Community ({comm_id[:8]}...)", f"[Open X Community]({tw_url})"

    if "/status/" in tw_url:
        parts = tw_url.split("/")
        handle = parts[3] if len(parts) > 3 else "Post"
        return f"@{clean_md(handle)}", f"[Post by @{clean_md(handle)}]({tw_url})"

    handle = tw_url.rstrip("/").split("/")[-1].split("?")[0].lstrip("@")
    clean_h = clean_md(handle)
    return f"@{clean_h}", f"[https://x.com{clean_h}]({tw_url})"
async def analyze_token(ca: str):
    dex_res, rug_res = await asyncio.gather(
        asyncio.to_thread(_fetch_dexscreener, ca),
        asyncio.to_thread(_fetch_rugcheck, ca),
    )

    pairs = dex_res.get("pairs") or []
    pair = max(pairs, key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0)) if pairs else {}
    pair_addr = pair.get("pairAddress") or ""
    dex_base = pair.get("baseToken") or {}
    rug_meta = rug_res.get("tokenMeta") or {}

    symbol = clean_md(dex_base.get("symbol") or rug_meta.get("symbol") or "Unknown")
    raw_mc = float(pair.get("marketCap") or pair.get("fdv") or 0)
    mc = format_mc(raw_mc)
    liquidity = format_mc((pair.get("liquidity") or {}).get("usd") or 0)
    vol_24h = format_mc((pair.get("volume") or {}).get("h24") or 0)

    # 1. X Handle & X Connection
    x_handle, x_conn = parse_twitter_info(pair, rug_res)

    # 2. Top Supply % & Whales (from RugCheck)
    top_holders = rug_res.get("topHolders") or []
    known_accounts = rug_res.get("knownAccounts") or {}

    non_pool_holders = []
    for h in top_holders:
        addr = h.get("address") or ""
        owner = h.get("owner") or addr
        acct_info = known_accounts.get(owner) or known_accounts.get(addr) or {}
        acct_type = str(acct_info.get("type") or "").upper()
        acct_name = str(acct_info.get("name") or "").lower()
        if acct_type == "AMM" or any(k in acct_name for k in ("raydium", "pool", "amm", "pump", "meteora", "orca")):
            continue
        non_pool_holders.append(h)

    top_10_pct = round(sum(float(h.get("pct") or 0) for h in non_pool_holders[:10]), 2)
    top_20_pct = round(sum(float(h.get("pct") or 0) for h in non_pool_holders[:20]), 2)

    whales = 0
    for h in non_pool_holders:
        pct = float(h.get("pct") or 0)
        usd_val = (pct / 100.0) * raw_mc
        if usd_val >= 10000 or pct >= 2.0:
            whales += 1

    # 3. Top 20 Wallets Total PnL Record
    traders = await asyncio.to_thread(_fetch_top_traders_dex, pair_addr)
    green_wallets = 0
    red_wallets = 0
    net_pnl_usd = 0.0
    checked_wallets = 0

    if traders:
        for t in traders[:20]:
            bought = float(t.get("boughtUsd") or t.get("buyUsd") or t.get("bought") or 0)
            sold = float(t.get("soldUsd") or t.get("sellUsd") or t.get("sold") or 0)
            unrealized = float(t.get("unrealizedUsd") or t.get("holdingUsd") or 0)
            pnl = float(t.get("pnlUsd") or t.get("pnl") or ((sold + unrealized) - bought))
            checked_wallets += 1
            net_pnl_usd += pnl
            if pnl > 0:
                green_wallets += 1
            else:
                red_wallets += 1
    else:
        for h in non_pool_holders[:20]:
            pct = float(h.get("pct") or 0)
            pos_usd = (pct / 100.0) * raw_mc
            if pos_usd <= 0:
                continue
            checked_wallets += 1
            if pos_usd >= 250:
                green_wallets += 1
                net_pnl_usd += pos_usd
            else:
                red_wallets += 1

    # 4. Creator & Dev History
    creator = rug_res.get("creator") or ""
    dev_tokens = await asyncio.to_thread(_fetch_dev_tokens, creator) if creator else []
    dev_total = len(dev_tokens) if dev_tokens else (1 if creator else 0)

    best_token_text = "None"
    if dev_tokens:
        best = max(dev_tokens, key=lambda t: float(t.get("usd_market_cap") or 0))
        best_sym = clean_md(best.get("symbol") or "Unknown")
        best_mc = format_mc(best.get("usd_market_cap") or 0)
        best_token_text = f"${best_sym} (MC {best_mc})"

    lines = [
        f"📊 *${symbol}* | MC: *{mc}*",
        f"💧 *Liquidity:* {liquidity} | 📈 *24h Vol:* {vol_24h}",
        f"🐋 *Whales:* {whales}",
        "",
        "🏦 *Top Supply Distribution:*",
        f"• Top 10 Holders: *{top_10_pct}%*",
        f"• Top 20 Holders: *{top_20_pct}%*",
        "",
        f"🐦 *X Handle:* {x_handle}",
        f"🔗 *X Connection:* {x_conn}",
        "",
        "👨‍💻 *Dev History:*",
    ]
    if creator:
        lines.append(f"• Creator: `{creator[:6]}...{creator[-4:]}`")
    lines.append(f"• All-Time Tokens: {dev_total}")
    lines.append(f"• Dev's Best Token: {best_token_text}")
    lines.append("")
    lines.append(f"💼 *Top {checked_wallets} Wallets PnL Record:*")
    lines.append(f"🟢 Profitable (Green): *{green_wallets}*")
    lines.append(f"🔴 Losers / Dumped (Red): *{red_wallets}*")
    lines.append(f"💰 Net Top-{checked_wallets} PnL/Pos: *{format_mc(net_pnl_usd)}*")

    return "\n".join(lines)

@app.post("/")
@app.post("/api/index")
async def telegram_webhook(request: Request):
    update = await request.json()

    if "message" in update and "text" in update["message"]:
        chat_id = update["message"]["chat"]["id"]
        text = update["message"]["text"].strip()

        try:
            if text.startswith("/start"):
                reply = "✅ Bot is active! Send any Solana CA or link to scan."
            elif text.startswith("/debug"):
                ca = extract_ca(text.replace("/debug", ""))
                dex, rug = await asyncio.gather(
                    asyncio.to_thread(_fetch_dexscreener, ca),
                    asyncio.to_thread(_fetch_rugcheck, ca),
                )
                pairs = dex.get("pairs") or []
                pair = pairs[0] if pairs else {}
                traders = await asyncio.to_thread(_fetch_top_traders_dex, pair.get("pairAddress") or "")
                debug_out = {
                    "ca": ca,
                    "top_holders_count": len(rug.get("topHolders") or []),
                    "dex_traders_count": len(traders),
                    "creator": rug.get("creator"),
                }
                reply = f"```json\n{json.dumps(debug_out, indent=2)}\n```"
            else:
                ca = extract_ca(text)
                reply = await analyze_token(ca)
        except Exception as e:
            reply = f"⚠️ *Error:* {type(e).__name__}: {str(e)}"

        async with httpx.AsyncClient() as client:
            res = await client.post(
                f"{TELEGRAM_API}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": reply,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": True,
                },
            )
            if res.status_code != 200:
                await client.post(
                    f"{TELEGRAM_API}/sendMessage",
                    json={
                        "chat_id": chat_id,
                        "text": reply.replace("*", "").replace("`", ""),
                        "disable_web_page_preview": True,
                    },
                )

    return {"ok": True}

@app.get("/")
@app.get("/api/index")
def health_check():
    return {"status": "Bot is running!"}
