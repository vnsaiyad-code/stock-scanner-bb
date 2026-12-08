import json
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import gspread
import numpy as np
import pandas as pd
import yfinance as yf
from google.oauth2.service_account import Credentials

SPREADSHEET_ID = "1s8LybmXezn-xTqDgiKTBWGwkiK62O3qghuviUokeUKs"
SOURCE_SHEET = "NIFTY 500 SWING BB"
OUTPUT_SHEET = "ADVANCED ANALYSIS"
UNIVERSE_FILE = "ind_nifty500list.csv"
NIFTY_SYMBOL = "^NSEI"
IST = ZoneInfo("Asia/Kolkata")
OUTPUT_HEADERS = [
    "Date", "Rank", "Stock", "Current Price", "RSI", "MACD", "ADX",
    "Volume Ratio", "Relative Strength", "Sector Strength", "BB Quality",
    "ATR %", "Total Score", "Final Status", "Remarks"
]


def number(value):
    try:
        if value is None or str(value).strip() == "":
            return np.nan
        return float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return np.nan


def parse_scan_date(value):
    if isinstance(value, datetime):
        return value.date()
    text = str(value).strip()
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    parsed = pd.to_datetime(text, dayfirst=True, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.date()


def connect_sheets():
    raw = os.environ.get("GCP_CREDENTIALS")
    if not raw:
        raise RuntimeError("GitHub secret GCP_CREDENTIALS is missing")
    info = json.loads(raw)
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    client = gspread.authorize(creds)
    book = client.open_by_key(SPREADSHEET_ID)
    source = book.worksheet(SOURCE_SHEET)
    try:
        output = book.worksheet(OUTPUT_SHEET)
    except gspread.WorksheetNotFound:
        output = book.add_worksheet(title=OUTPUT_SHEET, rows=500, cols=len(OUTPUT_HEADERS))
    if output.row_values(1) != OUTPUT_HEADERS:
        output.update("A1:O1", [OUTPUT_HEADERS])
    return source, output


def fetch_history(ticker, period="6mo"):
    data = yf.download(ticker, period=period, interval="1d", auto_adjust=False,
                       progress=False, threads=False)
    if data is None or data.empty:
        return pd.DataFrame()
    if isinstance(data.columns, pd.MultiIndex):
        data.columns = data.columns.get_level_values(0)
    required = ["High", "Low", "Close", "Volume"]
    if not all(c in data.columns for c in required):
        return pd.DataFrame()
    data = data[required].copy()
    for col in required:
        data[col] = pd.to_numeric(data[col], errors="coerce")
    return data.dropna(subset=["High", "Low", "Close"])


def calculate_metrics(data):
    if len(data) < 30:
        return None
    close = data["Close"]
    high = data["High"]
    low = data["Low"]
    volume = data["Volume"].fillna(0)

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    macd_signal = macd_line.ewm(span=9, adjust=False).mean()

    up = high.diff()
    down = -low.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=data.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=data.index)
    tr = pd.concat([(high - low), (high - close.shift()).abs(),
                    (low - close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/14, adjust=False, min_periods=14).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1/14, adjust=False, min_periods=14).mean() / atr.replace(0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=1/14, adjust=False, min_periods=14).mean() / atr.replace(0, np.nan)
    di_sum = (plus_di + minus_di).replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / di_sum
    adx = dx.ewm(alpha=1/14, adjust=False, min_periods=14).mean()

    avg_volume = volume.rolling(20).mean().shift(1)
    volume_ratio = volume / avg_volume.replace(0, np.nan)
    middle = close.rolling(20).mean()
    std = close.rolling(20).std(ddof=0)
    upper = middle + 2 * std
    lower = middle - 2 * std
    width_pct = ((upper - lower) / middle.replace(0, np.nan)) * 100
    atr_pct = (atr / close.replace(0, np.nan)) * 100
    returns20 = (close.iloc[-1] / close.iloc[-21] - 1) * 100 if len(close) >= 21 else np.nan

    last = -1
    vals = {
        "price": close.iloc[last], "rsi": rsi.iloc[last],
        "macd": macd_line.iloc[last], "macd_signal": macd_signal.iloc[last],
        "adx": adx.iloc[last], "volume_ratio": volume_ratio.iloc[last],
        "middle": middle.iloc[last], "upper": upper.iloc[last],
        "lower": lower.iloc[last], "width_pct": width_pct.iloc[last],
        "atr_pct": atr_pct.iloc[last], "returns20": returns20,
    }
    if not np.isfinite(vals["price"]):
        return None
    return vals


def score_row(m, relative_strength, sector_strength):
    score = 0
    reasons = []
    if np.isfinite(m["rsi"]) and 50 <= m["rsi"] <= 70:
        score += 1
        reasons.append("RSI supportive")
    if np.isfinite(m["macd"]) and m["macd"] > m["macd_signal"]:
        score += 1
        reasons.append("MACD positive")
    if np.isfinite(m["adx"]) and m["adx"] >= 20:
        score += 1
        reasons.append("Trend strength present")
    if np.isfinite(m["volume_ratio"]) and m["volume_ratio"] >= 1.2:
        score += 1
        reasons.append("Volume above average")
    if np.isfinite(relative_strength) and relative_strength > 0:
        score += 1
        reasons.append("Outperforming Nifty")
    if np.isfinite(sector_strength) and sector_strength > 0:
        score += 1
        reasons.append("Industry group positive")
    # BB quality: close above middle band, not excessively stretched above upper band.
    if np.isfinite(m["middle"]) and np.isfinite(m["upper"]):
        if m["price"] >= m["middle"] and m["price"] <= m["upper"] * 1.03:
            score += 1
            reasons.append("BB position acceptable")
    # ATR quality: exclude unusually high daily volatility from the quality point.
    if np.isfinite(m["atr_pct"]) and 0 < m["atr_pct"] <= 5:
        score += 1
        reasons.append("ATR within review range")
    return score, "; ".join(reasons) if reasons else "Mixed technical readings"


def main():
    source, output = connect_sheets()
    records = source.get_all_records()
    if not records:
        raise RuntimeError(f"No rows found in {SOURCE_SHEET}")

    required = {"Scan Date", "Stock", "BUY Signal"}
    missing = required - set(records[0].keys())
    if missing:
        raise RuntimeError("Source sheet missing columns: " + ", ".join(sorted(missing)))

    dated = [(parse_scan_date(r.get("Scan Date")), r) for r in records]
    dated = [(d, r) for d, r in dated if d is not None]
    if not dated:
        raise RuntimeError("Could not read any valid Scan Date values")
    latest_date = max(d for d, _ in dated)
    today = datetime.now(IST).date()
    age = (today - latest_date).days
    if age < 0 or age > 4:
        raise RuntimeError(f"Latest BB scan date {latest_date:%d-%m-%Y} is stale (age {age} days); refusing to analyse old data")

    # Confirmed source format in scanner.py writes exactly BUY for positive signals.
    selected = []
    seen = set()
    for d, row in dated:
        if d != latest_date or str(row.get("BUY Signal", "")).strip().upper() != "BUY":
            continue
        stock = str(row.get("Stock", "")).strip().upper().replace(".NS", "")
        if stock and stock not in seen:
            selected.append(stock)
            seen.add(stock)

    if not selected:
        output.batch_clear([f"A2:O{max(output.row_count, 2)}"])
        print(f"No BUY rows found for latest scan date {latest_date:%d-%m-%Y}; output cleared")
        return

    universe = pd.read_csv(UNIVERSE_FILE)
    if not {"Symbol", "Industry"}.issubset(universe.columns):
        raise RuntimeError(f"{UNIVERSE_FILE} must contain Symbol and Industry columns")
    industry_map = dict(zip(universe["Symbol"].astype(str).str.upper(), universe["Industry"].astype(str)))

    nifty = fetch_history(NIFTY_SYMBOL)
    nifty_return = (nifty["Close"].iloc[-1] / nifty["Close"].iloc[-21] - 1) * 100 if len(nifty) >= 21 else np.nan
    metrics_by_stock = {}
    industry_returns = {}

    for stock in selected:
        try:
            hist = fetch_history(stock + ".NS")
            metrics = calculate_metrics(hist)
            if metrics is None:
                print(f"Skipping {stock}: insufficient price history")
                continue
            metrics_by_stock[stock] = metrics
            industry = industry_map.get(stock, "Unknown")
            industry_returns.setdefault(industry, []).append(metrics["returns20"])
            time.sleep(0.15)
        except Exception as exc:
            print(f"Skipping {stock}: {exc}")

    industry_medians = {k: float(np.nanmedian(v)) for k, v in industry_returns.items() if len(v)}
    rows = []
    for stock, m in metrics_by_stock.items():
        relative_strength = m["returns20"] - nifty_return if np.isfinite(m["returns20"]) and np.isfinite(nifty_return) else np.nan
        industry = industry_map.get(stock, "Unknown")
        sector_strength = industry_medians.get(industry, np.nan)
        score, remarks = score_row(m, relative_strength, sector_strength)
        rows.append({
            "Date": latest_date.strftime("%d-%m-%Y"),
            "Stock": stock,
            "Current Price": round(float(m["price"]), 2),
            "RSI": round(float(m["rsi"]), 2) if np.isfinite(m["rsi"]) else "",
            "MACD": "BULLISH" if m["macd"] > m["macd_signal"] else "BEARISH",
            "ADX": round(float(m["adx"]), 2) if np.isfinite(m["adx"]) else "",
            "Volume Ratio": round(float(m["volume_ratio"]), 2) if np.isfinite(m["volume_ratio"]) else "",
            "Relative Strength": round(float(relative_strength), 2) if np.isfinite(relative_strength) else "",
            "Sector Strength": round(float(sector_strength), 2) if np.isfinite(sector_strength) else "",
            "BB Quality": "GOOD" if m["price"] >= m["middle"] and m["price"] <= m["upper"] * 1.03 else "REVIEW",
            "ATR %": round(float(m["atr_pct"]), 2) if np.isfinite(m["atr_pct"]) else "",
            "Total Score": score,
            "Remarks": remarks,
        })

    rows.sort(key=lambda x: (x["Total Score"], number(x["Relative Strength"]) if x["Relative Strength"] != "" else -999), reverse=True)
    for rank, row in enumerate(rows, start=1):
        row["Rank"] = rank
        if rank <= 3:
            row["Final Status"] = "TOP 3 - REVIEW"
        elif row["Total Score"] >= 6:
            row["Final Status"] = "STRONG - REVIEW"
        elif row["Total Score"] >= 4:
            row["Final Status"] = "WATCH"
        else:
            row["Final Status"] = "NEEDS REVIEW"

    values = [[row.get(h, "") for h in OUTPUT_HEADERS] for row in rows]
    output.batch_clear([f"A2:O{max(output.row_count, 2)}"])
    if values:
        output.update(f"A2:O{len(values)+1}", values, value_input_option="USER_ENTERED")
    print(f"Advanced analysis complete: {len(rows)} BUY stocks from {latest_date:%d-%m-%Y}")


if __name__ == "__main__":
    main()
