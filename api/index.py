import os
import asyncio
import httpx
from fastapi import FastAPI, Request

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_API = "https://telegram.org" + TELEGRAM_TOKEN

def format_mc(value):
    if not value:
        return "$0"
    value = float(value)
    if value >= 1_000_000:
        return f"${value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"${value / 1_000:.1f}K"
    return f"${value:.0f}"

async def fetch_wallet_alltime_pnl(client: httpx.AsyncClient, wallet: str, headers: dict):
    """Fetches a single holder's All-Time Total PnL from their GMGN profile (like Image 7 & 8)."""
    try:
        url = f"https://gmgn.ai{wallet}"
        res = await client.get(url, headers=headers, timeout=4.0)
        if res.status_code == 200:
            w_data = res.json().get("data", {})
            # All-time realized + unrealized PnL across all tokens
            total_pnl = float(w_data.get("total_profit") or w_data.get("realized_profit_30d") or 0)
            return total_pnl
    except Exception:
        pass
    return None

async def analyze_token(ca: str):
    gmgn = "https://gmgn.ai"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Referer": f"{gmgn}/sol/token/{ca}"
    }
    
    async with httpx.AsyncClient(timeout=8.0) as client:
        # 1. Token Overview, X Connection, Security & Dev Info (Image 6)
        token_url = f"{gmgn}/defi/quotation/v1/tokens/sol/{ca}"
        res = await client.get(token_url, headers=headers)
        
        if res.status_code != 200:
            raise Exception(f"GMGN blocked Vercel's IP (HTTP {res.status_code}). We need a proxy or DexScreener/Helius backup.")
            
        data = res.json().get("data", {}).get("token", {})
        symbol = data.get("symbol", "Unknown")
        mc = format_mc(data.get("market_cap", 0))
        holder_count = data.get("holder_count", 0)
        creator = data.get("creator_address", "")
        
        # X Connection & Rename Count (Image 6: "X Connection 6")
        social = data.get("social_links") or {}
        twitter = social.get("twitter_username") or data.get("twitter_username") or "None"
        x_rename_count = data.get("twitter_rename_count") or social.get("twitter_rename_count") or 0
        
        # Dev Stats & Best Token (Image 6: "Dev's Best Token")
        dev_total = data.get("creator_created_count", 0)
        dev_rugs = data.get("creator_rug_count", 0)
        rug_prob = round((dev_rugs / dev_total * 100), 1) if dev_total > 0 else 0
        
        best_token_text = "None"
        if creator:
            try:
                dev_url = f"{gmgn}/api/v1/dev_created_tokens/sol/{creator}"
                dev_res = (await client.get(dev_url, headers=headers, timeout=4.0)).json()
                dev_tokens = dev_res.get("data", {}).get("tokens", []) or dev_res.get("data", [])
                if isinstance(dev_tokens, list) and dev_tokens:
                    best = max(dev_tokens, key=lambda t: float(t.get("ath_market_cap") or t.get("market_cap") or 0))
                    best_sym = best.get("symbol", "Unknown")
                    best_ath = format_mc(best.get("ath_market_cap") or best.get("market_cap") or 0)
                    best_token_text = f"${best_sym} (ATH MC {best_ath})"
            except Exception:
                best_token_text = "Unavailable"

        # 2. Top Holders List: Whales, Avg Entry MC & All-Time Wallet PnL (Images 3, 7, 8, 9)
        holders_url = f"{gmgn}/defi/quotation/v1/tokens/top_holders/sol/{ca}?limit=50"
        holders_res = (await client.get(holders_url, headers=headers)).json()
        holders = holders_res.get("data", [])

        whales = 0
        entry_mcs = []
        wallets_to_check = []

        for idx, h in enumerate(holders):
            # Skip liquidity pool (usually rank #1)
            if h.get("is_pool") or "pool" in str(h.get("tags", [])).lower():
                continue
                
            # Count whales (>$10k SOL/USD balance or whale tag)
            sol_bal = float(h.get("sol_balance") or 0)
            usd_val = float(h.get("usd_value") or 0)
            tags = str(h.get("maker_token_tags") or h.get("tags") or "")
            if "whale" in tags.lower() or sol_bal >= 50 or usd_val >= 10000:
                whales += 1
                
            # Collect Avg Entry MC (Image 9)
            avg_mc = float(h.get("avg_cost_mc") or h.get("buy_avg_mc") or 0)
            if avg_mc > 0:
                entry_mcs.append(avg_mc)
                
            # Queue top 25 real holders for concurrent All-Time Total PnL check
            addr = h.get("address")
            if addr and len(wallets_to_check) < 25:
                wallets_to_check.append(addr)

        # Fetch all 25 wallet profiles simultaneously so Vercel stays under 10 seconds
        pnl_results = await asyncio.gather(*[
            fetch_wallet_alltime_pnl(client, w, headers) for w in wallets_to_check
        ])

        green_wallets = 0
        red_wallets = 0
        for pnl in pnl_results:
            if pnl is not None:
                if pnl > 0:
                    green_wallets += 1
                else:
                    red_wallets += 1

        avg_entry_str = format_mc(sum(entry_mcs) / len(entry_mcs)) if entry_mcs else "N/A"
        checked_count = green_wallets + red_wallets

    return {
        "symbol": symbol,
        "mc": mc,
        "holders": holder_count,
        "whales": whales,
        "avg_entry": avg_entry_str,
        "twitter": twitter,
        "x_connections": x_rename_count,
        "dev_total": dev_total,
        "best_token": best_token_text,
        "rug_prob": rug_prob,
        "checked_count": checked_count,
        "green": green_wallets,
        "red": red_wallets
    }

@app.post("/")
@app.post("/api/index")
async def telegram_webhook(request: Request):
    update = await request.json()
    
    if "message" in update and "text" in update["message"]:
        chat_id = update["message"]["chat"]["id"]
        text = update["message"]["text"].strip()
        
        if text.startswith("/start"):
            reply = "✅ Bot is active! Send a Solana CA to scan Holder All-Time PnL, Whales, Avg Entry MC, Dev Best Token & X Connection."
        else:
            try:
                s = await analyze_token(text)
                reply = (
                    f"📊 *${s['symbol']}* | MC: *{s['mc']}*\n"
                    f"👥 *Holders:* {s['holders']} | 🐋 *Whales:* {s['whales']}\n"
                    f"🎯 *Top Holders Avg Entry MC:* {s['avg_entry']}\n\n"
                    f"🐦 *X Handle:* @{s['twitter']} (X Connections: {s['x_connections']})\n\n"
                    f"👨‍💻 *Dev History:*\n"
                    f"• All-Time Tokens: {s['dev_total']}\n"
                    f"• Dev's Best Token: {s['best_token']}\n"
                    f"• Rug Probability: {s['rug_prob']}%\n\n"
                    f"💼 *Holder All-Time Total PnL (Top {s['checked_count']} Wallets):*\n"
                    f"🟢 Profitable (Green): *{s['green']}*\n"
                    f"🔴 Losers (Red): *{s['red']}*"
                )
            except Exception as e:
                reply = f"⚠️ *Scan Failed:* {str(e)}"

        async with httpx.AsyncClient() as client:
            await client.post(
                f"{TELEGRAM_API}/sendMessage",
                json={"chat_id": chat_id, "text": reply, "parse_mode": "Markdown", "disable_web_page_preview": True}
            )
            
    return {"ok": True}

@app.get("/")
@app.get("/api/index")
def health_check():
    return {"status": "Bot is running!"}
