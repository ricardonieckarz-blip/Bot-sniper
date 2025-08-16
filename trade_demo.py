# trade_demo.py — Binance Spot TESTNET (Binance Connector)
# Replit: configure BINANCE_API_KEY e BINANCE_API_SECRET em Secrets

import os
from decimal import Decimal, ROUND_DOWN
from binance.spot import Spot

# ======== CONFIG =========
BASE_URL = "https://testnet.binance.vision"
SYMBOL = "BTCUSDT"

DRY_RUN = False          # True = só testa; False = executa de verdade
SPEND_USDT = Decimal("10")   # quanto gastar no BUY de mercado
SELL_BTC_DESIRED = Decimal("0.0002")  # qty alvo p/ SELL de mercado

# =========================

def d(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))

def round_step(qty: Decimal, step: Decimal) -> Decimal:
    # arredonda pra baixo conforme stepSize
    return (qty // step) * step

def get_client():
    api_key = os.getenv("BINANCE_API_KEY")
    api_secret = os.getenv("BINANCE_API_SECRET")
    if not api_key or not api_secret:
        raise RuntimeError("Faltam BINANCE_API_KEY / BINANCE_API_SECRET nos Secrets.")
    return Spot(api_key=api_key, api_secret=api_secret, base_url=BASE_URL)

def get_symbol_filters(client, symbol):
    info = client.exchange_info(symbol=symbol)
    sym = info["symbols"][0]
    lot = next(f for f in sym["filters"] if f["filterType"] == "LOT_SIZE")
    min_notional = next(f for f in sym["filters"] if f["filterType"] in ("NOTIONAL", "MIN_NOTIONAL"))
    step_size = d(lot["stepSize"])
    min_qty = d(lot["minQty"])
    min_not = d(min_notional.get("minNotional", min_notional.get("minNotional", "0")))
    return step_size, min_qty, min_not

def balances(client):
    acc = client.account()
    bals = {b["asset"]: Decimal(b["free"]) for b in acc["balances"]}
    usdt = bals.get("USDT", Decimal("0"))
    btc = bals.get("BTC", Decimal("0"))
    return usdt, btc

def ticker_price(client, symbol):
    return d(client.ticker_price(symbol)["price"])

def buy_market_quote(client, symbol, quote_usdt: Decimal):
    if DRY_RUN:
        client.new_order_test(symbol=symbol, side="BUY", type="MARKET",
                              quoteOrderQty=str(quote_usdt))
        return {"orderId": 0, "dryRun": True}
    else:
        return client.new_order(symbol=symbol, side="BUY", type="MARKET",
                                quoteOrderQty=str(quote_usdt))

def sell_market_qty(client, symbol, qty: Decimal):
    if DRY_RUN:
        client.new_order_test(symbol=symbol, side="SELL", type="MARKET",
                              quantity=str(qty))
        return {"orderId": 0, "dryRun": True}
    else:
        return client.new_order(symbol=symbol, side="SELL", type="MARKET",
                                quantity=str(qty))

def main():
    client = get_client()

    # ping + saldos + preço
    client.ping()
    print("✅ REST OK (ping)")
    usdt, btc = balances(client)
    print(f"💰 Saldos — USDT: {usdt} | BTC: {btc}")
    price = ticker_price(client, SYMBOL)
    print(f"📈 Preço {SYMBOL}: {price}")

    # filtros do símbolo
    step, min_qty, min_notional = get_symbol_filters(client, SYMBOL)

    # --- BUY MARKET por valor (quoteOrderQty) ---
    # Garante minNotional
    spend = max(SPEND_USDT, min_notional)
    print(f"\n→ BUY MARKET gastando {spend} USDT (DRY_RUN={DRY_RUN})…")
    try:
        resp = buy_market_quote(client, SYMBOL, spend)
        print("✅ BUY enviado:", resp.get("orderId", resp))
    except Exception as e:
        print("❌ Erro no BUY -", e)

    # Atualiza saldos
    usdt, btc = balances(client)
    print(f"\n✅ Saldos — USDT: {usdt} | BTC: {btc}")
    price = ticker_price(client, SYMBOL)
    print(f"✅ Preço {SYMBOL}: {price}")

    # --- SELL MARKET por quantidade (ajustada ao stepSize e minQty) ---
    sell_qty = max(SELL_BTC_DESIRED, min_qty)
    sell_qty = min(sell_qty, btc)  # não vender mais que o saldo
    sell_qty = round_step(sell_qty, step)

    if sell_qty < min_qty or sell_qty == 0:
        print(f"ℹ️ Qty {sell_qty} < minQty {min_qty}. Nada a vender.")
    else:
        print(f"\n→ SELL MARKET qty={sell_qty} (DRY_RUN={DRY_RUN})…")
        try:
            resp = sell_market_qty(client, SYMBOL, sell_qty)
            print("✅ SELL enviado:", resp.get("orderId", resp))
        except Exception as e:
            print("❌ Erro no SELL -", e)

    # abertas + ultimos trades (só pra visualizar)
    try:
        opens = client.get_open_orders(symbol=SYMBOL)
        print(f"\n📌 Ordens em aberto: {len(opens)}")
    except Exception as e:
        print("⚠️ Erro ao consultar abertas:", e)

    try:
        trades = client.my_trades(symbol=SYMBOL, limit=10)
        print("🧾 Últimos trades (10):")
        for t in trades[-10:]:
            side = "BUY" if t["isBuyer"] else "SELL"
            print(f"  #{t['id']} {side} qty={t['qty']} price={t['price']}")
    except Exception as e:
        print("⚠️ Erro ao consultar trades:", e)

if __name__ == "__main__":
    main()