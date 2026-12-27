import os
import asyncio
import httpx
from fastapi import FastAPI, Request

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_HOST = "api.telegram.org"
GMGN_HOST = "gmgn.ai"
DEX_HOST = "https://dexscreener.com"
RUG_HOST = "api.rugcheck.xyz"
TELEGRAM_API = f"https://{TG_HOST}/bot{TELEGRAM_TOKEN}"

def format_mc(value):
    if not value:
        return "$0"
    value = float(value)
    if value >= 1_000_000:
        return f"${value / 1_000_000:.2f}M"
    if value >= 1_000:
        return f"${value / 1_000:.1f}K"
    return f"${value:.0f}"

def safe_json(res: httpx.Response):
    if res.status_code != 200 or not res.text.strip():
        return None
    try:
        return res.json()
    except Exception:
        return None

async def fetch_wallet_alltime_pnl(client: httpx.AsyncClient, wallet: str, headers: dict):
    try:
        url = f"https://{GMGN_HOST}/defi/quotation/v1/smartmoney/sol/walletNew/{wallet}"
        res = await client.get(url, headers=headers, timeout=4.0)
        w_data = safe_json(res)
        if w_data and "data" in w_data:
            d = w_data["data"]
            return float(d.get("total_profit") or d.get("realized_profit_30d") or 0)
    except Exception:
        pass
    return None

async def analyze_token(ca: str):
    gmgn = f"https://{GMGN_HOST}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": f"{gmgn}/sol/token/{ca}"
    }
    
    async with httpx.AsyncClient(timeout=8.0) as client:
        # Try GMGN first
        token_res = await client.get(f"{gmgn}/defi/quotation/v1/tokens/sol/{ca}", headers=headers)
        gmgn_json = safe_json(token_res)

        # If GMGN blocks Vercel's IP, automatically use DexScreener + RugCheck
        if not gmgn_json or "data" not in gmgn_json:
            dex_res = await client.get(f"https://{DEX_HOST}/latest/dex/tokens/{ca}")
            rug_res = await client.get(f"https://{RUG_HOST}/v1/tokens/{ca}/report/summary")
            
            dex_data = safe_json(dex_res) or {}
            rug_data = safe_json(rug_res) or {}
            
            pairs = dex_data.get("pairs") or []
            if not pairs:
                raise Exception("Token not found on DexScreener or GMGN (invalid CA or not yet indexed).")
                
            pair = pairs[0]
            base = pair.get("baseToken", {})
            symbol = base.get("symbol", "Unknown")
            mc = format_mc(pair.get("marketCap") or pair.get("fdv") or 0)
            
            # Extract X (Twitter) link from DexScreener socials
            socials = pair.get("info", {}).get("socials", [])
            x_link = "None"
            for s in socials:
                if s.get("type") == "twitter":
                    x_link = s.get("url", "None")
                    break
                    
            risks = rug_data.get("risks") or []
            risk_score = rug_data.get("score", "N/A")
            risk_names = ", ".join([r.get("name", "") for r in risks[:3]]) if risks else "None detected"
            
            return (
                f"📊 *${symbol}* | MC: *{mc}*\n"
                f"🐦 *X (Twitter):* {x_link}\n\n"
                f"🛡️ *RugCheck Audit:*\n"
                f"• Risk Score: *{risk_score}*\n"
                f"• Top Flags: {risk_names}\n\n"
                f"⚠️ _Note: GMGN blocked Vercel's server IP for Holder PnL & Dev Best Token. Add a proxy key to unlock full GMGN holder PnL._"
            )

        # Full GMGN Parsing (when not blocked)
        data = gmgn_json.get("data", {}).get("token", {})
        symbol = data.get("symbol", "Unknown")
        mc = format_mc(data.get("market_cap", 0))
        holder_count = data.get("holder_count", 0)
        creator = data.get("creator_address", "")
        
        social = data.get("social_links") or {}
        twitter = social.get("twitter_username") or data.get("twitter_username") or "None"
        x_rename_count = data.get("twitter_rename_count") or social.get("twitter_rename_count") or 0
        
        dev_total = data.get("creator_created_count", 0)
        dev_rugs = data.get("creator_rug_count", 0)
        rug_prob = round((dev_rugs / dev_total * 100), 1) if dev_total > 0 else 0
        
        best_token_text = "None"
        if creator:
            dev_res = await client.get(f"{gmgn}/api/v1/dev_created_tokens/sol/{creator}", headers=headers, timeout=4.0)
            dev_json = safe_json(dev_res)
            if dev_json:
                dev_tokens = dev_json.get("data", {}).get("tokens", []) or dev_json.get("data", [])
                if isinstance(dev_tokens, list) and dev_tokens:
                    best = max(dev_tokens, key=lambda t: float(t.get("ath_market_cap") or t.get("market_cap") or 0))
                    best_sym = best.get("symbol", "Unknown")
                    best_ath = format_mc(best.get("ath_market_cap") or best.get("market_cap") or 0)
                    best_token_text = f"${best_sym} (ATH MC {best_ath})"

        holders_res = await client.get(f"{gmgn}/defi/quotation/v1/tokens/top_holders/sol/{ca}?limit=50", headers=headers)
        holders_json = safe_json(holders_res) or {}
        holders = holders_json.get("data", [])

        whales = 0
        entry_mcs = []
        wallets_to_check = []

        for h in holders:
            if h.get("is_pool") or "pool" in str(h.get("tags", [])).lower():
                continue
            sol_bal = float(h.get("sol_balance") or 0)
            usd_val = float(h.get("usd_value") or 0)
            tags = str(h.get("maker_token_tags") or h.get("tags") or "")
            if "whale" in tags.lower() or sol_bal >= 50 or usd_val >= 10000:
                whales += 1
            avg_mc = float(h.get("avg_cost_mc") or h.get("buy_avg_mc") or 0)
            if avg_mc > 0:
                entry_mcs.append(avg_mc)
            addr = h.get("address")
            if addr and len(wallets_to_check) < 25:
                wallets_to_check.append(addr)

        pnl_results = await asyncio.gather(*[
            fetch_wallet_alltime_pnl(client, w, headers) for w in wallets_to_check
        ])

        green_wallets = sum(1 for p in pnl_results if p is not None and p > 0)
        red_wallets = sum(1 for p in pnl_results if p is not None and p <= 0)
        avg_entry_str = format_mc(sum(entry_mcs) / len(entry_mcs)) if entry_mcs else "N/A"
        checked_count = green_wallets + red_wallets

        return (
            f"📊 *${symbol}* | MC: *{mc}*\n"
            f"👥 *Holders:* {holder_count} | 🐋 *Whales:* {whales}\n"
            f"🎯 *Top Holders Avg Entry MC:* {avg_entry_str}\n\n"
            f"🐦 *X Handle:* @{twitter} (X Connections: {x_rename_count})\n\n"
            f"👨‍💻 *Dev History:*\n"
            f"• All-Time Tokens: {dev_total}\n"
            f"• Dev's Best Token: {best_token_text}\n"
            f"• Rug Probability: {rug_prob}%\n\n"
            f"💼 *Holder All-Time Total PnL (Top {checked_count} Wallets):*\n"
            f"🟢 Profitable (Green): *{green_wallets}*\n"
            f"🔴 Losers (Red): *{red_wallets}*"
        )

@app.post("/")
@app.post("/api/index")
async def telegram_webhook(request: Request):
    update = await request.json()
    
    if "message" in update and "text" in update["message"]:
        chat_id = update["message"]["chat"]["id"]
        text = update["message"]["text"].strip()
        
        if text.startswith("/start"):
            reply = "✅ Bot is active! Send a Solana CA to scan."
        else:
            try:
                reply = await analyze_token(text)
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
