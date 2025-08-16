# history.py — Consulta de saldos, ordens e trades no Binance Spot TESTNET
# Requer: pip install binance-connector  (você já tem)
# Usa Secrets: BINANCE_API_KEY e BINANCE_API_SECRET

import os
from datetime import datetime, timezone
from binance.spot import Spot

# ======= CONFIG =======
BASE_URL = "https://testnet.binance.vision"   # Testnet oficial
SYMBOL   = "BTCUSDT"                           # troque se quiser (ex.: ETHUSDT)

# ======= AUTH/CLIENT =======
API_KEY    = os.getenv("BINANCE_API_KEY")
API_SECRET = os.getenv("BINANCE_API_SECRET")
if not API_KEY or not API_SECRET:
    raise RuntimeError("Faltam BINANCE_API_KEY / BINANCE_API_SECRET nos Secrets do Replit.")

client = Spot(api_key=API_KEY, api_secret=API_SECRET, base_url=BASE_URL)

def ms_to_iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")

def show_balances():
    acc = client.account()
    bals = {b["asset"]: b for b in acc["balances"]}
    def pick(asset):
        b = bals.get(asset, {"free": "0", "locked": "0"})
        return float(b["free"]), float(b["locked"])
    usdt_free, usdt_locked = pick("USDT")
    btc_free,  btc_locked  = pick("BTC")
    print(f"💰 Saldos — USDT: free {usdt_free:.8f} locked {usdt_locked:.8f} | "
          f"BTC: free {btc_free:.8f} locked {btc_locked:.8f}")

def show_open_orders():
    oo = client.get_open_orders(symbol=SYMBOL)
    print(f"\n📌 Ordens EM ABERTO ({SYMBOL}): {len(oo)}")
    for o in oo:
        print(f"  #{o['orderId']} {o['side']:>4} {o['type']:<6} "
              f"q={o['origQty']} p={o.get('price','0')} status={o['status']} "
              f"{ms_to_iso(o['time'])}")

def show_all_orders(limit=10):
    ao = client.get_all_orders(symbol=SYMBOL, limit=limit)
    print(f"\n📜 Últimas {len(ao)} ORDENS ({SYMBOL}):")
    for o in ao:
        print(f"  #{o['orderId']} {o['side']:>4} {o['type']:<6} "
              f"status={o['status']:<9} "
              f"q={o['origQty']} exec={o['executedQty']} "
              f"p={o.get('price','0')} "
              f"avgQuote={o.get('cummulativeQuoteQty','0')} "
              f"{ms_to_iso(o['time'])}")

def show_trades(limit=10):
    tr = client.my_trades(symbol=SYMBOL, limit=limit)
    print(f"\n🔹 Últimos {len(tr)} TRADES (fills) ({SYMBOL}):")
    for t in tr:
        side = "BUY" if t["isBuyer"] else "SELL"
        print(f"  tradeId={t['id']} orderId={t['orderId']} {side:<4} "
              f"q={t['qty']} p={t['price']} quote={t['quoteQty']} "
              f"{ms_to_iso(t['time'])}")

def main():
    try:
        client.ping()
        print("✅ REST OK (ping)")
        show_balances()
        show_open_orders()
        show_all_orders(limit=10)
        show_trades(limit=10)
    except Exception as e:
        print("❌ Erro ao consultar histórico:", e)

if __name__ == "__main__":
    main()