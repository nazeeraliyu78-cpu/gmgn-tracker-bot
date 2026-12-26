
import os
import httpx
from fastapi import FastAPI, Request
from curl_cffi import requests as cffi_requests

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_API = f"https://telegram.org{TELEGRAM_TOKEN}"

def analyze_token(ca: str):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": f"https://gmgn.ai{ca}"
    }
    
    # 1. Fetch Token & Dev Info (Solana endpoint)
    token_url = f"https://gmgn.ai{ca}"
    token_res = cffi_requests.get(token_url, headers=headers, impersonate="chrome110", timeout=5).json()
    
    data = token_res.get("data", {}).get("token", {})
    dev_total = data.get("creator_created_count", 0)
    dev_rugs = data.get("creator_rug_count", 0)
    rug_prob = round((dev_rugs / dev_total * 100), 2) if dev_total > 0 else 0

    # 2. Fetch Top 200 Holders & Classify PnL
    holders_url = f"https://gmgn.ai{ca}?limit=200"
    holders_res = cffi_requests.get(holders_url, headers=headers, impersonate="chrome110", timeout=5).json()
    holders = holders_res.get("data", [])

    winners = 0
    losers = 0

    for h in holders:
        pnl = (h.get("realized_profit") or 0) + (h.get("unrealized_profit") or 0)
        if pnl > 0:
            winners += 1
        else:
            losers += 1

    return {
        "name": data.get("symbol", "Unknown"),
        "dev_total": dev_total,
        "dev_rugs": dev_rugs,
        "rug_prob": rug_prob,
        "total_checked": len(holders),
        "winners": winners,
        "losers": losers
    }

@app.post("/api/index")
async def telegram_webhook(request: Request):
    update = await request.json()
    
    if "message" in update and "text" in update["message"]:
        chat_id = update["message"]["chat"]["id"]
        text = update["message"]["text"].strip()
        
        if text.startswith("/start"):
            reply = "👋 Send me a Solana Contract Address (CA) to analyze holder PnL and dev history!"
        else:
            try:
                stats = analyze_token(text)
                reply = (
                    f"📊 *Token Analysis: ${stats['name']}*\n\n"
                    f"👨‍💻 *Dev History:*\n"
                    f"• All-Time Tokens: {stats['dev_total']}\n"
                    f"• Past Rugs: {stats['dev_rugs']}\n"
                    f"• Rug Probability: {stats['rug_prob']}%\n\n"
                    f"💼 *Holder PnL (Top {stats['total_checked']}):*\n"
                    f"🟢 Profitable Wallets: {stats['winners']}\n"
                    f"🔴 Losing Wallets: {stats['losers']}"
                )
            except Exception as e:
                reply = f"❌ Could not fetch GMGN data (Cloudflare block or invalid CA). Error: {str(e)}"

        async with httpx.AsyncClient() as client:
            await client.post(
                f"{TELEGRAM_API}/sendMessage",
                json={"chat_id": chat_id, "text": reply, "parse_mode": "Markdown"}
            )
            
    return {"ok": True}

@app.get("/")
def health_check():
    return {"status": "Bot is running!"}
