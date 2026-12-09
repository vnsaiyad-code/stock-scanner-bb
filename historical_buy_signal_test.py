import glob
import os
from datetime import datetime
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd

INPUT_DIR = "historical_data_test"
OUTPUT_DIR = "historical_buy_signal_results"
os.makedirs(OUTPUT_DIR, exist_ok=True)


def calculate_rsi(close, period=14):
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.rolling(period).mean()
    avg_loss = loss.rolling(period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def calculate_macd(close):
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    return macd, signal


def calculate_adx(data, period=14):
    high, low, close = data["High"], data["Low"], data["Close"]
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=data.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=data.index)
    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    plus_smoothed = plus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    minus_smoothed = minus_dm.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    plus_di = 100 * plus_smoothed / atr.replace(0, np.nan)
    minus_di = 100 * minus_smoothed / atr.replace(0, np.nan)
    di_sum = plus_di + minus_di
    dx = 100 * (plus_di - minus_di).abs() / di_sum.replace(0, np.nan)
    return dx.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def process_file(path):
    stock = os.path.basename(path).replace("_NS_daily.csv", "")
    df = pd.read_csv(path)
    required = ["Date", "Open", "High", "Low", "Close", "Volume"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"{stock}: missing columns {missing}")

    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=required).sort_values("Date").drop_duplicates("Date").reset_index(drop=True)

    # Exclude today's candle: it may still be forming during the workflow run.
    today_ist = pd.Timestamp(datetime.now(ZoneInfo("Asia/Kolkata")).date())
    df = df.loc[df["Date"].dt.normalize() < today_ist].reset_index(drop=True)
    if df.empty:
        raise ValueError(f"{stock}: no completed daily candles available before today")

    close, high, volume = df["Close"], df["High"], df["Volume"]
    df["DMA20"] = close.rolling(20).mean()
    df["DMA50"] = close.rolling(50).mean()
    df["DMA200"] = close.rolling(200).mean()
    df["RSI"] = calculate_rsi(close)
    df["MACD"], df["MACD_SIGNAL"] = calculate_macd(close)
    df["ADX"] = calculate_adx(df)
    df["AVG_VOLUME_20"] = volume.rolling(20).mean().shift(1)
    df["VOLUME_RATIO"] = volume / df["AVG_VOLUME_20"]
    df["BREAKOUT_PRICE"] = high.rolling(20).max().shift(1)
    df["BREAKOUT_PERCENT"] = ((close - df["BREAKOUT_PRICE"]) / df["BREAKOUT_PRICE"]) * 100
    df["BB_MIDDLE"] = close.rolling(20).mean()
    df["BB_STD"] = close.rolling(20).std()
    df["BB_UPPER"] = df["BB_MIDDLE"] + (df["BB_STD"] * 2)
    df["BB_LOWER"] = df["BB_MIDDLE"] - (df["BB_STD"] * 2)

    prev_close = close.shift(1)
    prev_bb_upper = df["BB_UPPER"].shift(1)
    df["BB_BREAKOUT"] = (close > df["BB_UPPER"]) & (prev_close <= prev_bb_upper)
    df["PRICE_ABOVE_DMA20"] = close > df["DMA20"]
    df["PRICE_ABOVE_DMA50"] = close > df["DMA50"]
    df["PRICE_ABOVE_DMA200"] = close > df["DMA200"]
    df["BULLISH_DMA_STRUCTURE"] = (df["DMA20"] > df["DMA50"]) & (df["DMA50"] > df["DMA200"])
    df["RSI_BULLISH"] = df["RSI"].between(52, 70, inclusive="both")
    df["MACD_BULLISH"] = df["MACD"] > df["MACD_SIGNAL"]
    df["ADX_GOOD"] = df["ADX"] >= 20
    df["VOLUME_GOOD"] = df["VOLUME_RATIO"] >= 1.5
    df["FRESH_BREAKOUT"] = close > df["BREAKOUT_PRICE"]
    df["BREAKOUT_WITHIN_5_PERCENT"] = df["BREAKOUT_PERCENT"].between(0, 5, inclusive="both")
    df["BB_POSITION_GOOD"] = close >= df["BB_MIDDLE"]

    score_cols = ["PRICE_ABOVE_DMA20", "PRICE_ABOVE_DMA50", "PRICE_ABOVE_DMA200", "BULLISH_DMA_STRUCTURE",
                  "RSI_BULLISH", "MACD_BULLISH", "ADX_GOOD", "VOLUME_GOOD", "FRESH_BREAKOUT",
                  "BREAKOUT_WITHIN_5_PERCENT", "BB_BREAKOUT", "BB_POSITION_GOOD"]
    df["QUALITY_SCORE"] = df[score_cols].fillna(False).astype(int).sum(axis=1)
    mandatory = (df["PRICE_ABOVE_DMA20"] & df["PRICE_ABOVE_DMA50"] & df["PRICE_ABOVE_DMA200"] &
                 df["BULLISH_DMA_STRUCTURE"] & df["FRESH_BREAKOUT"] & df["BREAKOUT_WITHIN_5_PERCENT"])
    df["BUY_SIGNAL"] = mandatory & (df["QUALITY_SCORE"] >= 9)

    # Entry is next trading session's Open; last-day signals have no known next Open yet.
    df["NEXT_TRADING_DATE"] = df["Date"].shift(-1)
    df["NEXT_OPEN"] = df["Open"].shift(-1)
    buys = df.loc[df["BUY_SIGNAL"]].copy()
    buys.insert(0, "Stock", stock)
    buys["Signal Date"] = buys["Date"].dt.strftime("%Y-%m-%d")
    buys["Entry Date"] = buys["NEXT_TRADING_DATE"].dt.strftime("%Y-%m-%d")
    cols = ["Stock", "Signal Date", "Close", "Entry Date", "NEXT_OPEN", "DMA20", "DMA50", "DMA200",
            "RSI", "MACD", "MACD_SIGNAL", "ADX", "VOLUME_RATIO", "BREAKOUT_PRICE", "BREAKOUT_PERCENT",
            "BB_MIDDLE", "BB_UPPER", "BB_LOWER", "QUALITY_SCORE"]
    buys = buys[cols].rename(columns={"NEXT_OPEN": "Next Day Opening Price", "MACD_SIGNAL": "MACD Signal",
                                     "VOLUME_RATIO": "Volume Ratio", "BREAKOUT_PRICE": "Breakout Price",
                                     "BREAKOUT_PERCENT": "Breakout %", "BB_MIDDLE": "BB Middle",
                                     "BB_UPPER": "BB Upper", "BB_LOWER": "BB Lower"})
    buys.to_csv(os.path.join(OUTPUT_DIR, f"{stock}_buy_signals.csv"), index=False)
    return buys, len(df), df["Date"].min(), df["Date"].max()


def main():
    files = sorted(glob.glob(os.path.join(INPUT_DIR, "*_NS_daily.csv")))
    if not files:
        raise FileNotFoundError(f"No *_NS_daily.csv files found in '{INPUT_DIR}'. Put the downloaded CSVs in that folder.")
    all_buys, summary = [], []
    for path in files:
        stock = os.path.basename(path).replace("_NS_daily.csv", "")
        try:
            buys, rows, start, end = process_file(path)
            all_buys.append(buys)
            summary.append({"Stock": stock, "Data Rows": rows, "Start Date": start.date(), "End Date": end.date(),
                            "BUY Signals": len(buys), "Signals Without Next-Day Open": int(buys["Next Day Opening Price"].isna().sum())})
            print(f"{stock}: {len(buys)} BUY signals")
        except Exception as exc:
            summary.append({"Stock": stock, "Error": str(exc)})
            print(f"ERROR {stock}: {exc}")
    summary_df = pd.DataFrame(summary)
    summary_df.to_csv(os.path.join(OUTPUT_DIR, "buy_signal_summary.csv"), index=False)
    if all_buys:
        combined = pd.concat(all_buys, ignore_index=True)
        combined = combined.sort_values(["Signal Date", "Stock"])
    else:
        combined = pd.DataFrame()
    combined.to_csv(os.path.join(OUTPUT_DIR, "historical_buy_signals.csv"), index=False)
    print("Historical BUY signal test completed.")


if __name__ == "__main__":
    main()
