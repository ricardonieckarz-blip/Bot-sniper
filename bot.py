# bot.py — Spot Trend-Follow (LONG-only) com trailing exit, PnL por trade e comando /10
# Requisitos: pip install binance-connector requests
# Testnet por padrão: BASE_URL=https://testnet.binance.vision
# Secrets obrigatórios: BINANCE_API_KEY, BINANCE_API_SECRET
# Recomendados:
# SYMBOL=BTCUSDT    INTERVAL=1m
# SPEND_USDT=10     COOLDOWN_SEC=45     MAX_POSITION=1
# ENTRY_VOL_MULT=1.3  ATR_WIN=14  ATR_PCT_MIN=0.0015
# EMA_FAST=20  EMA_SLOW=50
# TRAIL_PCT=0.004   USE_EMA_EXIT=true   HARD_SL_PCT=0.0
# TP_PCT=0.0 (0 desliga), DRY_RUN=false
# TELEGRAM_TOKEN, TELEGRAM_CHAT_ID  (para avisos e comandos /10)

import os, time, math
from decimal import Decimal, ROUND_DOWN, getcontext
import requests
from binance.spot import Spot

getcontext().prec = 28

# ========= Secrets / Config =========
BASE_URL   = os.getenv("BASE_URL", "https://testnet.binance.vision").strip("/")
SYMBOL     = os.getenv("SYMBOL", "BTCUSDT").upper()
INTERVAL   = os.getenv("INTERVAL", "1m")

SPEND_USDT   = Decimal(os.getenv("SPEND_USDT", "10"))
COOLDOWN_SEC = int(os.getenv("COOLDOWN_SEC", "45"))
MAX_POSITION = int(os.getenv("MAX_POSITION", "1"))
DRY_RUN      = os.getenv("DRY_RUN", "false").lower() == "true"

# regime / sinais
ENTRY_VOL_MULT = float(os.getenv("ENTRY_VOL_MULT", "1.3"))   # quoteVol > MULT * média(20)
ATR_WIN        = int(os.getenv("ATR_WIN", "14"))
ATR_PCT_MIN    = float(os.getenv("ATR_PCT_MIN", "0.0015"))   # 0.15%: abaixo disso considera quieto
EMA_FAST       = int(os.getenv("EMA_FAST", "20"))
EMA_SLOW       = int(os.getenv("EMA_SLOW", "50"))

# saídas
TRAIL_PCT   = float(os.getenv("TRAIL_PCT", "0.004"))         # 0.4% trailing do topo
USE_EMA_EXIT= os.getenv("USE_EMA_EXIT", "true").lower() == "true"
HARD_SL_PCT = float(os.getenv("HARD_SL_PCT", "0.0"))         # 0 desliga
TP_PCT      = float(os.getenv("TP_PCT", "0.0"))              # 0 desliga

# Telegram (opcional)
TG_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TG_CHAT  = os.getenv("TELEGRAM_CHAT_ID", "")

API_KEY    = os.getenv("BINANCE_API_KEY")
API_SECRET = os.getenv("BINANCE_API_SECRET")
if not API_KEY or not API_SECRET:
    raise RuntimeError("Faltam BINANCE_API_KEY / BINANCE_API_SECRET.")

client = Spot(api_key=API_KEY, api_secret=API_SECRET, base_url=BASE_URL)

# ========= Utils =========
def ok(m):   print("✅", m)
def info(m): print("ℹ️", m)
def warn(m): print("⚠️", m)
def err(m):  print("❌", m)

def tg(msg: str):
    if not TG_TOKEN or not TG_CHAT: return
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      json={"chat_id": TG_CHAT, "text": msg}, timeout=10)
    except Exception: pass

_last_update_id = 0
def tg_check_commands():
    """Lê comandos do Telegram e retorna lista de textos."""
    global _last_update_id
    if not TG_TOKEN or not TG_CHAT:
        return []
    try:
        url = f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates"
        params = {"timeout": 0}
        if _last_update_id:
            params["offset"] = _last_update_id + 1
        r = requests.get(url, params=params, timeout=5).json()
        if not r.get("ok"):
            return []
        out = []
        for up in r.get("result", []):
            _last_update_id = up["update_id"]
            msg = up.get("message") or {}
            if str(msg.get("chat", {}).get("id")) != str(TG_CHAT): 
                continue
            text = (msg.get("text") or "").strip()
            if text:
                out.append(text)
        return out
    except Exception:
        return []

def floor_step(x: Decimal, step: Decimal) -> Decimal:
    if step == 0: return x
    return (x // step) * step

def get_filters(symbol: str):
    ex = client.exchange_info(symbol=symbol)["symbols"][0]["filters"]
    def ff(name): 
        for f in ex: 
            if f.get("filterType")==name: return f
        return None
    lot  = ff("LOT_SIZE"); pricef = ff("PRICE_FILTER")
    minnot= ff("MIN_NOTIONAL") or ff("NOTIONAL")
    step = Decimal(lot["stepSize"]) if lot else Decimal("0.000001")
    min_qty = Decimal(lot["minQty"]) if lot else Decimal("0.000001")
    tick = Decimal(pricef["tickSize"]) if pricef else Decimal("0.01")
    min_not = Decimal(minnot["minNotional"]) if minnot else Decimal("5")
    return step, min_qty, min_not, tick

def klines(symbol: str, interval: str, limit=200):
    return client.klines(symbol, interval, limit=limit)

def ema(series, n):
    k = 2/(n+1)
    ema_val = None
    out = []
    for v in series:
        v = float(v)
        ema_val = v if ema_val is None else (v*k + ema_val*(1-k))
        out.append(ema_val)
    return out

def true_range(h, l, c_prev):
    return max(h - l, abs(h - c_prev), abs(l - c_prev))

def atr(highs, lows, closes, n):
    trs = []
    for i in range(1, len(closes)):
        trs.append(true_range(highs[i], lows[i], closes[i-1]))
    trs.insert(0, highs[0]-lows[0])  # primeira TR
    return ema(trs, n)

def balances():
    acc = client.account()
    bal = {b["asset"]: Decimal(b["free"]) for b in acc["balances"]}
    base_asset = SYMBOL.replace("USDT","")
    usdt = bal.get("USDT", Decimal("0"))
    base = bal.get(base_asset, Decimal("0"))
    return usdt, base

def equity_now():
    usdt, base = balances()
    px = Decimal(client.ticker_price(symbol=SYMBOL)["price"])
    return usdt + base*px, usdt, base, px

def can_enter(now_price: float, ema_f: float, ema_s: float, rel_vol: float, atr_pct: float) -> bool:
    if ema_f <= ema_s: return False
    if atr_pct < ATR_PCT_MIN: return False
    if rel_vol < ENTRY_VOL_MULT: return False
    return True

# ========= Estado da posição / PnL =========
IN_POSITION = False
ENTRY_PRICE = None          # Decimal
ENTRY_QTY   = Decimal("0")
HIGH_SINCE  = None
LAST_BUY_TS = 0.0
PNL_TOTAL   = Decimal("0")  # acumulado na sessão

# ========= Execução =========
def market_buy_quote(symbol: str, spend_usdt: Decimal):
    if DRY_RUN:
        info(f"[DRY] BUY {spend_usdt} USDT")
        return {"orderId": 0, "executedQty": None}
    return client.new_order(symbol=symbol, side="BUY", type="MARKET", quoteOrderQty=str(spend_usdt))

def market_sell_qty(symbol: str, qty: Decimal, step: Decimal):
    q = floor_step(qty, step)
    if q <= 0:
        warn("Qty para SELL <= 0")
        return None
    if DRY_RUN:
        info(f"[DRY] SELL qty={q}")
        return {"orderId": 0}
    return client.new_order(symbol=symbol, side="SELL", type="MARKET", quantity=str(q))

# ========= Core =========
def should_exit(price: float, ema_f: float) -> str|None:
    global HIGH_SINCE, ENTRY_PRICE
    reasons = []
    if HIGH_SINCE is not None and TRAIL_PCT > 0:
        if price <= HIGH_SINCE * (1.0 - TRAIL_PCT):
            reasons.append("TRAIL")
    if USE_EMA_EXIT and ema_f > 0:
        if price < ema_f:
            reasons.append("EMA_FALL")
    if HARD_SL_PCT > 0 and ENTRY_PRICE is not None:
        if price <= float(ENTRY_PRICE) * (1.0 - HARD_SL_PCT):
            reasons.append("HARD_SL")
    if TP_PCT > 0 and ENTRY_PRICE is not None:
        if price >= float(ENTRY_PRICE) * (1.0 + TP_PCT):
            reasons.append("TP")
    return reasons[0] if reasons else None

def handle_telegram_commands():
    cmds = tg_check_commands()
    for t in cmds:
        if t.strip() == "/10":
            eq, usdt, base, px = equity_now()
            tg(f"📊 Saldo\nUSDT: {usdt}\n{SYMBOL[:-4]}: {base}\nPreço {SYMBOL}: {px}\nEquity (USDT): {eq}")

def main():
    global IN_POSITION, ENTRY_PRICE, ENTRY_QTY, HIGH_SINCE, LAST_BUY_TS, PNL_TOTAL

    client.ping(); ok("REST OK (ping)")
    step, min_qty, min_not, tick = get_filters(SYMBOL)
    ok(f"Filtros — step:{step} minQty:{min_qty} minNotional:{min_not} tick:{tick}")
    eq, usdt, base, px = equity_now()
    ok(f"Equity inicial — {eq} (USDT:{usdt} | {SYMBOL[:-4]}:{base} @ {px})")
    tg(f"🤖 Trend bot iniciado | {SYMBOL} {INTERVAL} | DRY_RUN={DRY_RUN}")

    while True:
        try:
            handle_telegram_commands()

            ks = klines(SYMBOL, INTERVAL, limit=max(EMA_SLOW, ATR_WIN)+20)
            opens  = [float(k[1]) for k in ks]
            highs  = [float(k[2]) for k in ks]
            lows   = [float(k[3]) for k in ks]
            closes = [float(k[4]) for k in ks]
            qvols  = [float(k[7]) for k in ks]  # quote volume

            o, c, qv = opens[-2], closes[-2], qvols[-2]
            dirc = "GREEN" if c > o else ("RED" if c < o else "DOJI")

            ema_f = ema(closes, EMA_FAST)[-2]
            ema_s = ema(closes, EMA_SLOW)[-2]
            atr_arr = atr(highs, lows, closes, ATR_WIN)
            atr_val = atr_arr[-2]
            atr_pct = atr_val / c if c > 0 else 0.0
            vol_mean20 = sum(qvols[-22:-2]) / 20.0 if len(qvols) >= 22 else max(qvols[-22:-2])
            rel_vol = qv / max(vol_mean20, 1e-9)

            price_now = float(client.ticker_price(symbol=SYMBOL)["price"])

            info(f"{SYMBOL} {INTERVAL} o:{o:.2f} c:{c:.2f} dir:{dirc} volRel:{rel_vol:.2f} atr%:{atr_pct*100:.2f} emaF:{ema_f:.2f} emaS:{ema_s:.2f}")

            # ====== EXIT (se em posição)
            if IN_POSITION:
                HIGH_SINCE = max(HIGH_SINCE or price_now, price_now)
                reason = should_exit(price_now, ema_f)
                if reason:
                    # vender
                    sell_px = Decimal(str(price_now))
                    qty = ENTRY_QTY if ENTRY_QTY > 0 else balances()[1]
                    if not DRY_RUN:
                        r = market_sell_qty(SYMBOL, qty, step)
                        ok(f"SELL enviado: {r.get('orderId') if r else 'N/A'}")
                    # PnL
                    pnl = (sell_px - ENTRY_PRICE) * ENTRY_QTY
                    pnl_pct = (pnl / (ENTRY_PRICE*ENTRY_QTY) * Decimal("100")) if ENTRY_PRICE*ENTRY_QTY > 0 else Decimal("0")
                    PNL_TOTAL += pnl

                    tg(
                        "📑 Trade fechado\n"
                        f"Qty: {ENTRY_QTY.normalize()}\n"
                        f"Entrada: {ENTRY_PRICE}\n"
                        f"Saída ({reason}): {sell_px}\n"
                        f"PnL: {('+' if pnl>=0 else '')}{pnl:.4f} USDT ({pnl_pct:.3f}%)\n"
                        f"PnL acumulado: {PNL_TOTAL:.4f} USDT"
                    )

                    IN_POSITION = False
                    ENTRY_PRICE = None
                    ENTRY_QTY   = Decimal("0")
                    HIGH_SINCE  = None
                    LAST_BUY_TS = time.time()
                    time.sleep(2)
                    continue

            # ====== ENTRY (se fora)
            if not IN_POSITION:
                since = time.time() - LAST_BUY_TS
                if since < COOLDOWN_SEC:
                    info(f"Cooldown {COOLDOWN_SEC-int(since)}s…"); time.sleep(2); continue

                # só 0 ou 1 posição
                # (nesta versão não mantemos TP pendente; MAX_POSITION controla via IN_POSITION)
                if dirc == "GREEN" and can_enter(price_now, ema_f, ema_s, rel_vol, atr_pct):
                    info("→ SINAL BUY válido (tendência + volRel + atr%).")
                    if not DRY_RUN:
                        od = market_buy_quote(SYMBOL, SPEND_USDT)
                        if "executedQty" in od and od["executedQty"]:
                            qty = Decimal(str(od["executedQty"]))
                        else:
                            qty = Decimal(str(SPEND_USDT)) / Decimal(str(price_now))
                        ENTRY_QTY   = qty
                        ENTRY_PRICE = Decimal(str(price_now))
                        IN_POSITION = True
                        HIGH_SINCE  = price_now
                        tg(f"🟩 ENTRY BUY {qty.normalize()} @ {price_now:.2f}")
                    else:
                        ENTRY_QTY   = (Decimal(str(SPEND_USDT)) / Decimal(str(price_now)))
                        ENTRY_PRICE = Decimal(str(price_now))
                        IN_POSITION = True
                        HIGH_SINCE  = price_now
                        info("[DRY] Entrada marcada")
                        tg(f"[DRY] 🟩 ENTRY BUY ~{ENTRY_QTY.normalize()} @ {price_now:.2f}")

                    LAST_BUY_TS = time.time()

            time.sleep(3)

        except Exception as e:
            err(f"Loop erro: {e}")
            time.sleep(3)

if __name__ == "__main__":
    main()