#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Replit-ready Bot Sniper (1 ordem por vez)
- Exchange: Binance USDT-M (padrão) ou Spot
- Dispara cedo (parâmetros via env AGGRESSIVE=1)
- Garante: uma única ordem/posição por vez
- SL por ATR, TP por R:R, trailing opcional
- Lê configs via variáveis de ambiente (Secrets do Replit)
"""

import os
import time
import json
import traceback
from datetime import datetime, timezone
from typing import Dict, Any

import numpy as np
import pandas as pd
import ccxt
from ta.momentum import RSIIndicator
from ta.volatility import AverageTrueRange
from ta.trend import EMAIndicator

print("🚀 Bot iniciado e monitorando mercado...")

# ----------------- Helpers de ENV -----------------
def env_str(name, default=None):
    v = os.getenv(name)
    return v if v not in (None, "") else default

def env_float(name, default: float):
    try:
        return float(os.getenv(name, default))
    except Exception:
        return float(default)

def env_int(name, default: int):
    try:
        return int(float(os.getenv(name, default)))
    except Exception:
        return int(default)

def env_bool(name, default: bool):
    v = os.getenv(name)
    return default if v is None else str(v).strip().lower() in ("1", "true", "yes", "y", "on")

# ----------------- Config -----------------
AGGRESSIVE = env_bool("AGGRESSIVE", True)

CONFIG = {
    "exchange": env_str("EXCHANGE", "binanceusdm"),
    "symbol": env_str("SYMBOL", "BTC/USDT"),
    "timeframe": env_str("TIMEFRAME", "1m"),
    "lookback_candles": env_int("LOOKBACK", 500),
    "poll_seconds": env_int("POLL_SECONDS", 5),

    "testnet": env_bool("TESTNET", False),
    "leverage": env_int("LEVERAGE", 10),
    "reduce_only": True,
    "one_order_at_a_time": True,
    "hedge_mode": False,

    "use_fixed_usdt": True,
    "order_usdt": env_float("ORDER_USDT", 20.0),
    "balance_pct": env_float("BALANCE_PCT", 0.15),
    "max_notional_usdt": env_float("MAX_NOTIONAL", 200.0),

    "window_breakout": env_int("WIN_BREAKOUT", 20),
    "min_breakout_bps": env_int("MIN_BREAKOUT_BPS", 5 if AGGRESSIVE else 8),

    "rsi_period": env_int("RSI_PERIOD", 14),
    "ema_fast": env_int("EMA_FAST", 9),
    "ema_slow": env_int("EMA_SLOW", 21),

    "momentum_bias": env_float("MOMENTUM_BIAS", 0.8 if AGGRESSIVE else 0.5),
    "volume_spike_factor": env_float("VOL_SPIKE_FACTOR", 1.05 if AGGRESSIVE else 1.2),

    "allow_long": env_bool("ALLOW_LONG", True),
    "allow_short": env_bool("ALLOW_SHORT", True),

    "atr_period": env_int("ATR_PERIOD", 14),
    "atr_mult_sl": env_float("ATR_MULT_SL", 1.5),
    "tp_rr": env_float("TP_RR", 1.8),

    "use_trailing": env_bool("USE_TRAILING", True),
    "trailing_pct": env_float("TRAILING_PCT", 0.35),

    "cooldown_after_close_sec": env_int("COOLDOWN_SEC", 10),
    "dry_run": env_bool("DRY_RUN", True),

    "log_level": env_str("LOG_LEVEL", "INFO"),
}

def log(msg, level="INFO"):
    levels = ["DEBUG", "INFO", "WARN", "ERROR"]
    if levels.index(level) >= levels.index(CONFIG["log_level"]):
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        print(f"[{ts}] {level}: {msg}", flush=True)

# ----------------- Exchange / Dados -----------------
def get_exchange():
    ex_id = CONFIG["exchange"]
    if ex_id not in ccxt.exchanges:
        raise ValueError(f"Exchange '{ex_id}' não suportada.")

    # Em DRY_RUN não precisa passar chaves (evita endpoints privados)
    kwargs = {"enableRateLimit": True, "options": {}}
    if not CONFIG["dry_run"]:
        kwargs.update({
            "apiKey": os.getenv("BINANCE_KEY", ""),
            "secret": os.getenv("BINANCE_SECRET", ""),
        })

    ex = getattr(ccxt, ex_id)(kwargs)

    if ex_id in ("binance", "binanceusdm") and CONFIG["testnet"]:
        ex.set_sandbox_mode(True)
        log("Testnet habilitada.", "INFO")
    return ex

def fetch_ohlcv(ex, symbol, timeframe, limit):
    return ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)

def to_df(ohlcv):
    df = pd.DataFrame(ohlcv, columns=["time", "open", "high", "low", "close", "volume"])
    df["time"] = pd.to_datetime(df["time"], unit="ms", utc=True)
    return df

def add_indicators(df):
    df = df.copy()
    df["rsi"] = RSIIndicator(close=df["close"], window=CONFIG["rsi_period"]).rsi()
    df["ema_fast"] = EMAIndicator(close=df["close"], window=CONFIG["ema_fast"]).ema_indicator()
    df["ema_slow"] = EMAIndicator(close=df["close"], window=CONFIG["ema_slow"]).ema_indicator()
    df["atr"] = AverageTrueRange(df["high"], df["low"], df["close"], window=CONFIG["atr_period"]).average_true_range()
    df["vol_ma20"] = df["volume"].rolling(20).mean()
    df["maxN"] = df["high"].rolling(CONFIG["window_breakout"]).max()
    df["minN"] = df["low"].rolling(CONFIG["window_breakout"]).min()
    return df

def pct_from_bps(bps_val):
    return bps_val / 10000.0

# ----------------- Estado / Tamanho -----------------
def position_and_orders_state(ex, symbol) -> Dict[str, Any]:
    s = {"has_position": False, "side": None, "qty": 0.0, "entry_price": None, "has_open_orders": False}
    try:
        if CONFIG["exchange"] == "binanceusdm":
            for p in ex.fetch_positions([symbol]):
                contracts = float(p.get("contracts", 0) or 0)
                if abs(contracts) > 0:
                    s.update(
                        has_position=True,
                        side=("long" if contracts > 0 else "short"),
                        qty=abs(contracts),
                        entry_price=float(p.get("entryPrice") or p.get("entry_price") or 0.0),
                    )
                    break
        else:
            base = symbol.split("/")[0]
            bal = ex.fetch_balance()
            qty = (bal.get(base, {}) or {}).get("total", 0.0) or 0.0
            if qty and qty > 1e-10:
                s.update(has_position=True, side="long", qty=qty)
        s["has_open_orders"] = len(ex.fetch_open_orders(symbol=symbol)) > 0
    except Exception as e:
        log(f"Erro ao checar posição/ordens: {e}", "ERROR")
    return s

def can_open_new_trade(state):
    return (not CONFIG["one_order_at_a_time"]) or (not state["has_position"] and not state["has_open_orders"])

def notional_to_qty(notional_usdt, price):
    return max(0.0, round(float(notional_usdt) / float(price), 6))

def pick_order_size_usdt(ex):
    if CONFIG["use_fixed_usdt"]:
        amt = CONFIG["order_usdt"]
    else:
        bal = ex.fetch_balance()
        usdt = (bal.get("USDT", {}) or {}).get("free", 0.0) or 0.0
        amt = float(usdt) * float(CONFIG["balance_pct"])
    return min(amt, CONFIG["max_notional_usdt"])

# ----------------- Sinais -----------------
def compute_signals(prev, row) -> Dict[str, bool]:
    mb = CONFIG["momentum_bias"]
    eps = pct_from_bps((1 - mb) * CONFIG["min_breakout_bps"])
    delta_rsi = 10.0 * mb
    vol_factor = max(1.0, CONFIG["volume_spike_factor"] - (0.3 * mb))
    vol_spike = True if (row["vol_ma20"] and row["vol_ma20"] > 0) is False else (row["volume"] >= vol_factor * row["vol_ma20"])
    long_ok = (row["close"] >= (row["maxN"] * (1 - eps))) and (row["ema_fast"] > row["ema_slow"]) and (row["rsi"] >= (50.0 - delta_rsi)) and vol_spike
    short_ok = (row["close"] <= (row["minN"] * (1 + eps))) and (row["ema_fast"] < row["ema_slow"]) and (row["rsi"] <= (50.0 + delta_rsi)) and vol_spike
    return {"long": bool(long_ok), "short": bool(short_ok)}

# ----------------- Ordem + Proteções -----------------
def place_order_and_protections(ex, side: str, price: float, atr: float):
    notional = pick_order_size_usdt(ex)
    qty = notional_to_qty(notional, price)
    if qty <= 0:
        log("Qty <= 0 — ajuste ORDER_USDT.", "ERROR")
        return

    if atr is None or np.isnan(atr) or atr <= 0:
        atr = price * 0.003

    if side == "long":
        sl = price - CONFIG["atr_mult_sl"] * atr
        risk = price - sl
        tp = price + CONFIG["tp_rr"] * risk
    else:
        sl = price + CONFIG["atr_mult_sl"] * atr
        risk = sl - price
        tp = price - CONFIG["tp_rr"] * risk

    log(
        f"Ordem {side.upper()} qty≈{qty} @~{price:.2f} | SL {sl:.2f} | TP {tp:.2f} | trailing={CONFIG['use_trailing']}",
        "INFO",
    )

    if CONFIG["dry_run"]:
        log("DRY-RUN: não enviarei ordens.", "INFO")
        return

    try:
        if CONFIG["exchange"] == "binanceusdm":
            try:
                mkt_id = ex.market_id(CONFIG["symbol"])  # "BTC/USDT" -> "BTCUSDT"
                ex.set_leverage(CONFIG["leverage"], mkt_id)
            except Exception as e:
                log(f"Leverage (ok se já setado): {e}", "WARN")

        order = ex.create_order(
            symbol=CONFIG["symbol"], type="market", side=side, amount=qty, params={}
        )
        log(f"Ordem enviada: {order.get('id', '?')}", "INFO")

        # SL separado
        try:
            ex.create_order(
                CONFIG["symbol"],
                "stop_market",
                ("sell" if side == "long" else "buy"),
                qty,
                {"stopPrice": float(sl), "reduceOnly": True},
            )
        except Exception as e:
            log(f"SL separado falhou (ok em alguns casos): {e}", "WARN")

        # TP separado
        try:
            ex.create_order(
                CONFIG["symbol"],
                "take_profit_market",
                ("sell" if side == "long" else "buy"),
                qty,
                {"stopPrice": float(tp), "reduceOnly": True},
            )
        except Exception as e:
            log(f"TP separado falhou (ok em alguns casos): {e}", "WARN")

        # Trailing (se disponível)
        if CONFIG["use_trailing"]:
            try:
                ex.create_order(
                    CONFIG["symbol"],
                    "TRAILING_STOP_MARKET",
                    ("sell" if side == "long" else "buy"),
                    qty,
                    {"callbackRate": round(CONFIG["trailing_pct"], 2), "reduceOnly": True},
                )
            except Exception as e:
                log(f"Trailing via CCXT indisponível (normal): {e}", "WARN")

    except Exception as e:
        log(f"Erro ao enviar ordens: {e}", "ERROR")
        traceback.print_exc()

# ----------------- Loop Principal -----------------
def main_loop():
    ex = get_exchange()
    symbol = CONFIG["symbol"]
    last_action = 0

    need_hist = max(
        CONFIG["window_breakout"],
        CONFIG["ema_slow"],
        CONFIG["rsi_period"],
        CONFIG["atr_period"],
    ) + 5

    while True:
        try:
            # Garante que 'ex' existe; se caiu, recria
            try:
                _ = ex.id
            except Exception:
                ex = get_exchange()

            # dados + indicadores
            df = add_indicators(
                to_df(fetch_ohlcv(ex, symbol, CONFIG["timeframe"], CONFIG["lookback_candles"]))
            )
            if len(df) < need_hist:
                log("Aguardando histórico suficiente...", "INFO")
                time.sleep(CONFIG["poll_seconds"])
                continue

            row_prev, row = df.iloc[-2], df.iloc[-1]

            # estado atual
            state = position_and_orders_state(ex, symbol)
            if CONFIG["one_order_at_a_time"] and (state["has_position"] or state["has_open_orders"]):
                log("Já existe posição/ordem aberta — aguardando encerrar.", "INFO")
                time.sleep(CONFIG["poll_seconds"])
                continue

            # cooldown
            if last_action and (time.time() - last_action) < CONFIG["cooldown_after_close_sec"]:
                time.sleep(CONFIG["poll_seconds"])
                continue

            # sinais
            sig = compute_signals(row_prev, row)
            price = float(row["close"])
            atr = float(row["atr"]) if not np.isnan(row["atr"]) else None

            log(
                f"SIG L={sig['long']} S={sig['short']} | close={price:.2f} "
                f"rsi={row['rsi']:.1f} vol={row['volume']:.2f}/{row['vol_ma20']:.2f}",
                "INFO",
            )

            # entradas
            if sig["long"] and CONFIG["allow_long"]:
                log(">> LONG", "INFO")
                place_order_and_protections(ex, "buy", price, atr)
                last_action = time.time()

            elif sig["short"] and CONFIG["allow_short"] and CONFIG["exchange"] == "binanceusdm":
                log(">> SHORT", "INFO")
                place_order_and_protections(ex, "sell", price, atr)
                last_action = time.time()

            else:
                time.sleep(CONFIG["poll_seconds"])

        except KeyboardInterrupt:
            log("Encerrado pelo usuário.", "INFO")
            break
        except Exception as e:
            log(f"Erro no loop principal: {str(e)}", "ERROR")
            time.sleep(CONFIG["poll_seconds"])

# ----------------- Entry -----------------
if __name__ == "__main__":
    log(json.dumps({k: v for k, v in CONFIG.items() if k != "log_level"}, ensure_ascii=False), "DEBUG")
    main_loop()