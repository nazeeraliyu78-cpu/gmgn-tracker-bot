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
SOL_HOST = ".".join(["api", "mainnet-beta", "solana", "com"])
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
    value = float(value)
    if value >= 1_000_000:
        return f"${value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"${value / 1_000:.1f}K"
    return f"${value:.0f}"

def _fetch_dexscreener(ca: str):
    try:
        url = f"https://{DEX_HOST}/latest/dex/tokens/{ca}"
        res = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6.0)
        if res.status_code == 200:
            return res.json()
    except Exception:
        pass
    return {}

def _fetch_pumpfun(ca: str):
    for host in (PUMP_V3, PUMP_V1):
        try:
            url = f"https://{host}/coins/{ca}"
            res = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=5.0)
            if res.status_code == 200 and res.text.strip():
                data = res.json()
                if isinstance(data, dict) and data.get("mint"):
                    return data
        except Exception:
            continue
    return {}

def _fetch_sol_holders(ca: str):
    try:
        url = f"https://{SOL_HOST}"
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getTokenLargestAccounts",
            "params": [ca]
        }
        res = requests.post(url, json=payload, timeout=6.0)
        if res.status_code == 200:
            return res.json()
    except Exception:
        pass
    return {}

def _fetch_onchain_creator(ca: str):
    try:
        url = f"https://{SOL_HOST}"
        # Get oldest transaction signatures for the mint to find deployer
        res = requests.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "getSignaturesForAddress", "params": [ca, {"limit": 100}]},
            timeout=5.0
        )
        sigs = res.json().get("result") or []
        if not sigs:
            return ""
        oldest_sig = sigs[-1].get("signature")
        tx_res = requests.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "getTransaction", "params": [oldest_sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}]},
            timeout=5.0
        )
        tx = tx_res.json().get("result") or {}
        keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
        for k in keys:
            if isinstance(k, dict) and k.get("signer"):
                return k.get("pubkey") or ""
            elif isinstance(k, str):
                return k
    except Exception:
        pass
    return ""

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
                timeout=5.0
            )
            if res.status_code == 200:
                data = res.json()
                coins = data if isinstance(data, list) else (data.get("coins") or [])
                if coins:
                    return coins
        except Exception:
            continue
    return []

async def analyze_token(ca: str):
    dex_res, pump_res, rpc_res = await asyncio.gather(
        asyncio.to_thread(_fetch_dexscreener, ca),
        asyncio.to_thread(_fetch_pumpfun, ca),
        asyncio.to_thread(_fetch_sol_holders, ca),
    )

    pairs = dex_res.get("pairs") or []
    # Pick the pair with highest liquidity
    pair = max(pairs, key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0)) if pairs else {}
    dex_base = pair.get("baseToken") or {}

    symbol = clean_md(pump_res.get("symbol") or dex_base.get("symbol") or "Unknown")
    raw_mc = float(
        pair.get("marketCap")
        or pair.get("fdv")
        or pump_res.get("usd_market_cap")
        or 0
    )
    mc = format_mc(raw_mc)
    liquidity = format_mc((pair.get("liquidity") or {}).get("usd") or 0)
    vol_24h = format_mc((pair.get("volume") or {}).get("h24") or 0)

    # Extract Twitter/X handle
    twitter = "None"
    pump_tw = pump_res.get("twitter") or ""
    if pump_tw:
        twitter = clean_md(pump_tw.rstrip("/").split("/")[-1].lstrip("@"))
    else:
        for s in (pair.get("info") or {}).get("socials") or []:
            if s.get("type") == "twitter" and s.get("url"):
                twitter = clean_md(s["url"].rstrip("/").split("/")[-1].lstrip("@"))
                break

    # Top holders & whales from Solana Mainnet RPC
    accounts = (rpc_res.get("result") or {}).get("value") or []
    whales = 0
    top_holder_pct = 0.0
    total_supply = float(pump_res.get("total_supply") or 1_000_000_000_000_000) / 1_000_000
    if total_supply <= 0:
        total_supply = 1_000_000_000

    non_pool_accounts = []
    for idx, acc in enumerate(accounts):
        ui_amt = float(acc.get("uiAmount") or 0)
        pct = (ui_amt / total_supply) * 100
        if idx == 0 and pct > 15:
            continue
        non_pool_accounts.append((ui_amt, pct))
        usd_val = (ui_amt / total_supply) * raw_mc
        if usd_val >= 10000 or pct >= 2.0:
            whales += 1

    if non_pool_accounts:
        top_holder_pct = round(sum(p for _, p in non_pool_accounts[:10]), 1)

    # Creator & Dev history
    creator = pump_res.get("creator") or await asyncio.to_thread(_fetch_onchain_creator, ca)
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
        f"🐋 *Whales:* {whales} | 🏦 *Top 10 Supply:* {top_holder_pct}%",
        "",
        f"🐦 *X Handle:* @{twitter}",
        "",
        "👨‍💻 *Dev History:*",
    ]
    if creator:
        lines.append(f"• Creator: `{creator[:6]}...{creator[-4:]}`")
    lines.append(f"• All-Time Tokens: {dev_total}")
    lines.append(f"• Dev's Best Token: {best_token_text}")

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
                dex = await asyncio.to_thread(_fetch_dexscreener, ca)
                pump = await asyncio.to_thread(_fetch_pumpfun, ca)
                debug_out = {
                    "ca": ca,
                    "dex_pairs": len(dex.get("pairs") or []),
                    "dex_symbol": ((dex.get("pairs") or [{}])[0].get("baseToken") or {}).get("symbol"),
                    "pump_symbol": pump.get("symbol"),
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
                    "disable_web_page_preview": True
                }
            )
            # Fallback to plain text if Telegram Markdown ever fails
            if res.status_code != 200:
                await client.post(
                    f"{TELEGRAM_API}/sendMessage",
                    json={
                        "chat_id": chat_id,
                        "text": reply.replace("*", "").replace("`", ""),
                        "disable_web_page_preview": True
                    }
                )
            
    return {"ok": True}

@app.get("/")
@app.get("/api/index")
def health_check():
    return {"status": "Bot is running!"}
