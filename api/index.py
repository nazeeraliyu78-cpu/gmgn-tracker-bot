import os
import json
import asyncio
import urllib.parse
import httpx
from fastapi import FastAPI, Request

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
SCRAPER_API_KEY = os.environ.get("SCRAPER_API_KEY", "")

TG_HOST = "api.telegram.org"
GMGN_HOST = "gmgn.ai"
SCRAPER_HOST = "https://scraperapi.com"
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

async def fetch_gmgn_json(client: httpx.AsyncClient, path: str, headers: dict):
    target_url = f"https://{GMGN_HOST}{path}"
    if SCRAPER_API_KEY:
        encoded_url = urllib.parse.quote(target_url, safe="")
        proxy_url = f"http://{SCRAPER_HOST}?api_key={SCRAPER_API_KEY}&url={encoded_url}&keep_headers=true"
        res = await client.get(proxy_url, headers=headers, timeout=9.0)
    else:
        res = await client.get(target_url, headers=headers, timeout=6.0)
        
    if res.status_code == 200 and res.text.strip():
        try:
            return res.json()
        except Exception:
            return {"_raw": res.text[:300]}
    return {"_status": res.status_code, "_raw": res.text[:300]}

async def fetch_wallet_alltime_pnl(client: httpx.AsyncClient, wallet: str, headers: dict):
    # Check GMGN's v1 wallet stat endpoint
    data = await fetch_gmgn_json(client, f"/api/v1/wallet_stat/sol/{wallet}/all", headers)
    d = data.get("data") or {}
    if isinstance(d, dict) and ("total_profit" in d or "realized_profit" in d):
        return float(d.get("total_profit") or (float(d.get("realized_profit") or 0) + float(d.get("unrealized_profit") or 0)))
    
    # Fallback to smartmoney walletNew endpoint
    data2 = await fetch_gmgn_json(client, f"/defi/quotation/v1/smartmoney/sol/walletNew/{wallet}", headers)
    d2 = data2.get("data") or {}
    if isinstance(d2, dict) and ("total_profit" in d2 or "realized_profit_30d" in d2):
        return float(d2.get("total_profit") or d2.get("realized_profit_30d") or 0)
    return None

async def analyze_token(ca: str):
    gmgn = f"https://{GMGN_HOST}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": f"{gmgn}/sol/token/{ca}",
        "Origin": gmgn
    }
    
    async with httpx.AsyncClient(timeout=9.5) as client:
        # 1. Fetch Token Info & Top Holders simultaneously
        t1, h1 = await asyncio.gather(
            fetch_gmgn_json(client, f"/api/v1/token_info/sol/{ca}", headers),
            fetch_gmgn_json(client, f"/api/v1/tokens/top_holders/sol/{ca}?limit=50", headers)
        )
        
        # Fallback to quotation endpoints if v1 returned empty
        if not t1.get("data"):
            t1 = await fetch_gmgn_json(client, f"/defi/quotation/v1/tokens/sol/{ca}", headers)
        if not h1.get("data"):
            h1 = await fetch_gmgn_json(client, f"/defi/quotation/v1/tokens/top_holders/sol/{ca}?limit=50", headers)

        if t1.get("_status") and t1.get("_status") != 200:
            raise Exception(f"GMGN returned HTTP {t1.get('_status')}. Check ScraperAPI credits/key.")

        raw_t = t1.get("data") or {}
        data = raw_t.get("token") if isinstance(raw_t, dict) and "token" in raw_t else raw_t
        if not isinstance(data, dict):
            data = {}

        symbol = data.get("symbol") or "Unknown"
        mc = format_mc(data.get("market_cap") or data.get("mc") or 0)
        holder_count = data.get("holder_count") or 0
        creator = data.get("creator_address") or data.get("dev_address") or ""
        
        # X Connection & Rename Count
        social = data.get("social_links") or {}
        twitter = social.get("twitter_username") or data.get("twitter_username") or "None"
        x_rename_count = data.get("twitter_rename_count") or social.get("twitter_rename_count") or 0
        
        # Dev Stats & Best Token
        dev_total = data.get("creator_created_count") or 0
        dev_rugs = data.get("creator_rug_count") or 0
        rug_prob = round((dev_rugs / dev_total * 100), 1) if dev_total > 0 else 0
        
        # Process Holders List
        h_raw = h1.get("data") or []
        holders = h_raw.get("list") if isinstance(h_raw, dict) else h_raw
        if not isinstance(holders, list):
            holders = []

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
            # Check top 12 non-pool holders concurrently to stay fast & save credits
            if addr and len(wallets_to_check) < 12:
                wallets_to_check.append(addr)

        # 2. Fetch Dev's Best Token & Top 12 Holders All-Time PnL simultaneously
        tasks = [fetch_wallet_alltime_pnl(client, w, headers) for w in wallets_to_check]
        if creator:
            tasks.append(fetch_gmgn_json(client, f"/api/v1/dev_created_tokens/sol/{creator}", headers))

        results = await asyncio.gather(*tasks)
        
        best_token_text = "None"
        if creator:
            dev_res = results[-1]
            pnl_results = results[:-1]
            dev_raw = dev_res.get("data") or {}
            dev_tokens = dev_raw.get("tokens") if isinstance(dev_raw, dict) else dev_raw
            if isinstance(dev_tokens, list) and dev_tokens:
                best = max(dev_tokens, key=lambda t: float(t.get("ath_market_cap") or t.get("market_cap") or 0))
                best_sym = best.get("symbol", "Unknown")
                best_ath = format_mc(best.get("ath_market_cap") or best.get("market_cap") or 0)
                best_token_text = f"${best_sym} (ATH MC {best_ath})"
        else:
            pnl_results = results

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
            reply = "✅ Bot is active with ScraperAPI! Send a Solana CA to scan."
        elif text.startswith("/debug "):
            ca = text.replace("/debug ", "").strip()
            async with httpx.AsyncClient(timeout=9.0) as client:
                headers = {"User-Agent": "Mozilla/5.0", "Referer": f"https://{GMGN_HOST}/sol/token/{ca}"}
                r1 = await fetch_gmgn_json(client, f"/api/v1/token_info/sol/{ca}", headers)
                reply = f"```json\n{json.dumps(r1)[:3500]}\n```"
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
    return {"status": "Bot is running!", "scraper_active": bool(SCRAPER_API_KEY)}
