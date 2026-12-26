import os
import httpx
from fastapi import FastAPI, Request
from curl_cffi import requests as cffi_requests

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_API = f"https://telegram.org{TELEGRAM_TOKEN}"

def format_mc(value):
    if not value:
        return "$0"
    value = float(value)
    if value >= 1_000_000:
        return f"${value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"${value / 1_000:.1f}K"
    return f"${value:.0f}"

def analyze_token(ca: str):
    base_gmgn = "https://gmgn.ai"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": f"{base_gmgn}/sol/token/{ca}"
    }
    
    # 1. Fetch Token, Dev Stats & X Connection from GMGN
    token_url = f"{base_gmgn}/defi/quotation/v1/tokens/sol/{ca}"
    res = cffi_requests.get(token_url, headers=headers, impersonate="chrome110", timeout=6)
    
    if res.status_code == 403:
        raise Exception("GMGN Cloudflare blocked Vercel's IP (403 Forbidden). We need a proxy or DexScreener/Helius fallback.")
        
    token_res = res.json()
    data = token_res.get("data", {}).get("token", {})
    symbol = data.get("symbol", "Unknown")
    creator = data.get("creator_address", "")
    
    # X / Twitter Info
    social = data.get("social_links", {}) or {}
    twitter_handle = social.get("twitter_username") or data.get("twitter_username")
    x_link = f"https://x.com{twitter_handle}" if twitter_handle else "None linked"
    
    # Dev All-Time & Rug Stats
    dev_total = data.get("creator_created_count", 0)
    dev_rugs = data.get("creator_rug_count", 0)
    rug_prob = round((dev_rugs / dev_total * 100), 2) if dev_total > 0 else 0

    # 2. Fetch Dev's Best Token
    best_token_text = "N/A"
    if creator:
        try:
            dev_url = f"{base_gmgn}/api/v1/dev_created_tokens/sol/{creator}"
            dev_res = cffi_requests.get(dev_url, headers=headers, impersonate="chrome110", timeout=5).json()
            dev_tokens = dev_res.get("data", {}).get("tokens", []) or dev_res.get("data", [])
            
            if isinstance(dev_tokens, list) and len(dev_tokens) > 0:
                best = max(dev_tokens, key=lambda t: float(t.get("ath_market_cap") or t.get("market_cap") or 0))
                best_sym = best.get("symbol", "Unknown")
                best_ath = format_mc(best.get("ath_market_cap") or best.get("market_cap") or 0)
                best_token_text = f"${best_sym} (ATH: {best_ath})"
        except Exception:
            best_token_text = "Unavailable"

    # 3. Fetch Top 200 Holders & Classify Winners vs Losers
    holders_url = f"{base_gmgn}/defi/quotation/v1/tokens/top_holders/sol/{ca}?limit=200"
    holders_res = cffi_requests.get(holders_url, headers=headers, impersonate="chrome110", timeout=6).json()
    holders = holders_res.get("data", [])

    winners = 0
    losers = 0

    for h in holders:
        pnl = float(h.get("realized_profit") or 0) + float(h.get("unrealized_profit") or 0)
        if pnl > 0:
            winners += 1
        else:
            losers += 1

    total_checked = len(holders)
    win_pct = round((winners / total_checked * 100), 1) if total_checked > 0 else 0
    lose_pct = round((losers / total_checked * 100), 1) if total_checked > 0 else 0

    return {
        "symbol": symbol,
        "x_link": x_link,
        "dev_total": dev_total,
        "dev_rugs": dev_rugs,
        "rug_prob": rug_prob,
        "best_token": best_token_text,
        "total_checked": total_checked,
        "winners": winners,
        "win_pct": win_pct,
        "losers": losers,
        "lose_pct": lose_pct
    }

@app.post("/api/index")
async def telegram_webhook(request: Request):
    update = await request.json()
    
    if "message" in update and "text" in update["message"]:
        chat_id = update["message"]["chat"]["id"]
        text = update["message"]["text"].strip()
        
        if text.startswith("/start"):
            reply = "👋 Bot is connected! Send me a Solana CA to test."
        else:
            try:
                stats = analyze_token(text)
                reply = (
                    f"📊 *Token Analysis: ${stats['symbol']}*\n"
                    f"🐦 *X (Twitter):* {stats['x_link']}\n\n"
                    f"👨‍💻 *Dev Track Record:*\n"
                    f"• All-Time Tokens: {stats['dev_total']}\n"
                    f"• Best Dev Token: {stats['best_token']}\n"
                    f"• Past Rugs: {stats['dev_rugs']} ({stats['rug_prob']}% Rug Prob.)\n\n"
                    f"💼 *Holder PnL Breakdown (Top {stats['total_checked']}):*\n"
                    f"🟢 Profitable Wallets: {stats['winners']} ({stats['win_pct']}%)\n"
                    f"🔴 Losing Wallets: {stats['losers']} ({stats['lose_pct']}%)"
                )
            except Exception as e:
                reply = f"⚠️ *Status:* {str(e)}"

        async with httpx.AsyncClient() as client:
            await client.post(
                f"{TELEGRAM_API}/sendMessage",
                json={"chat_id": chat_id, "text": reply, "parse_mode": "Markdown", "disable_web_page_preview": True}
            )
            
    return {"ok": True}

@app.get("/")
def health_check():
    return {"status": "Bot is running!"}
