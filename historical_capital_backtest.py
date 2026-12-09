"""
Historical Capital Backtest
Educational historical simulation only. Does not place orders.

Inputs:
  historical_data_test/*_NS_daily.csv

Outputs:
  historical_capital_backtest_results/
    backtest_summary.csv
    trade_log.csv
    open_positions.csv
    daily_capital.csv
    selected_daily_signals.csv

Rules are intentionally aligned with scanner.py BUY logic:
- Price above DMA20/50/200
- DMA20 > DMA50 > DMA200
- Fresh 20-day breakout, 0%-5%
- QUALITY_SCORE >= 9 (12-point score)

Execution model:
- One selected BUY signal per signal date (highest score; symbol alphabetically breaks ties).
- Entry at next trading day's Open.
- If cash cannot cover the full rounded-up share quantity, skip that signal.
- No pending/retry of skipped signals.
- Whole shares only; quantity is rounded UP to the next integer.
- Target is 6.28%; no stop loss and no time exit.
- Target is considered hit if daily High >= target; modeled exit price is the target.
- Cash from target exits becomes available on the NEXT trading day, not for that day's Open buys.

Sheet-style capital progression:
- First planned investment size: Rs 15,000.
- Brokerage/charges: 0.12% of planned buy + target value (both sides).
- Income tax: 20.8% of profit remaining after charges.
- After-tax profit split 50% Self Dividend / 50% Growth Amount.
- Next planned investment size = current planned size + Growth Amount.
These rates reproduce the first rows supplied in the user's calculation sheet.
The Growth Amount is calculated from the planned sheet investment size; actual share
rounding may make the actual purchase cost slightly higher. That extra cost is paid
from cash, while the sheet's planned-row profit calculation remains unchanged.
On exit, actual principal spent + sheet Growth Amount returns to available cash.
"""

from __future__ import annotations

import glob
import math
import os
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd


INPUT_DIR = "historical_data_test"
OUTPUT_DIR = "historical_capital_backtest_results"

INITIAL_CAPITAL = Decimal("300000.00")
FIRST_INVESTMENT_SIZE = Decimal("15000.00")
TARGET_PCT = Decimal("0.0628")
CHARGES_RATE = Decimal("0.0012")
TAX_RATE = Decimal("0.208")
SELF_DIVIDEND_SHARE = Decimal("0.50")


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calculate_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.rolling(period).mean()
    avg_loss = loss.rolling(period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def calculate_macd(close: pd.Series):
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, adjust=False).mean()
    return macd, signal


def calculate_adx(data: pd.DataFrame, period: int = 14) -> pd.Series:
    high, low, close = data["High"], data["Low"], data["Close"]
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0.0),
        index=data.index,
    )
    minus_dm = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0.0),
        index=data.index,
    )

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


def load_stock_file(path: str) -> pd.DataFrame:
    stock = os.path.basename(path).replace("_NS_daily.csv", "")
    df = pd.read_csv(path)

    required = ["Date", "Open", "High", "Low", "Close", "Volume"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"{stock}: missing required columns: {missing}")

    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df = (
        df.dropna(subset=required)
        .sort_values("Date")
        .drop_duplicates("Date")
        .reset_index(drop=True)
    )

    # Match the existing historical signal script: exclude the current IST date.
    today_ist = pd.Timestamp(datetime.now(ZoneInfo("Asia/Kolkata")).date())
    df = df.loc[df["Date"].dt.normalize() < today_ist].copy().reset_index(drop=True)

    close = df["Close"]
    high = df["High"]
    volume = df["Volume"]

    df["DMA20"] = close.rolling(20).mean()
    df["DMA50"] = close.rolling(50).mean()
    df["DMA200"] = close.rolling(200).mean()
    df["RSI"] = calculate_rsi(close)
    df["MACD"], df["MACD_SIGNAL"] = calculate_macd(close)
    df["ADX"] = calculate_adx(df)

    df["AVG_VOLUME_20"] = volume.rolling(20).mean().shift(1)
    df["VOLUME_RATIO"] = volume / df["AVG_VOLUME_20"]
    df["BREAKOUT_PRICE"] = high.rolling(20).max().shift(1)
    df["BREAKOUT_PERCENT"] = (
        (close - df["BREAKOUT_PRICE"]) / df["BREAKOUT_PRICE"]
    ) * 100

    df["BB_MIDDLE"] = close.rolling(20).mean()
    df["BB_STD"] = close.rolling(20).std()
    df["BB_UPPER"] = df["BB_MIDDLE"] + (df["BB_STD"] * 2)

    prev_close = close.shift(1)
    prev_bb_upper = df["BB_UPPER"].shift(1)

    # Exact 12 score components used by scanner.py.
    df["PRICE_ABOVE_DMA20"] = close > df["DMA20"]
    df["PRICE_ABOVE_DMA50"] = close > df["DMA50"]
    df["PRICE_ABOVE_DMA200"] = close > df["DMA200"]
    df["BULLISH_DMA_STRUCTURE"] = (
        (df["DMA20"] > df["DMA50"]) & (df["DMA50"] > df["DMA200"])
    )
    df["RSI_BULLISH"] = df["RSI"].between(52, 70, inclusive="both")
    df["MACD_BULLISH"] = df["MACD"] > df["MACD_SIGNAL"]
    df["ADX_GOOD"] = df["ADX"] >= 20
    df["VOLUME_GOOD"] = df["VOLUME_RATIO"] >= 1.5
    df["FRESH_BREAKOUT"] = close > df["BREAKOUT_PRICE"]
    df["BREAKOUT_WITHIN_5_PERCENT"] = df["BREAKOUT_PERCENT"].between(
        0, 5, inclusive="both"
    )
    df["BB_BREAKOUT"] = (close > df["BB_UPPER"]) & (prev_close <= prev_bb_upper)
    df["BB_POSITION_GOOD"] = close >= df["BB_MIDDLE"]

    score_cols = [
        "PRICE_ABOVE_DMA20",
        "PRICE_ABOVE_DMA50",
        "PRICE_ABOVE_DMA200",
        "BULLISH_DMA_STRUCTURE",
        "RSI_BULLISH",
        "MACD_BULLISH",
        "ADX_GOOD",
        "VOLUME_GOOD",
        "FRESH_BREAKOUT",
        "BREAKOUT_WITHIN_5_PERCENT",
        "BB_BREAKOUT",
        "BB_POSITION_GOOD",
    ]
    df["QUALITY_SCORE"] = df[score_cols].fillna(False).astype(int).sum(axis=1)

    mandatory = (
        df["PRICE_ABOVE_DMA20"]
        & df["PRICE_ABOVE_DMA50"]
        & df["PRICE_ABOVE_DMA200"]
        & df["BULLISH_DMA_STRUCTURE"]
        & df["FRESH_BREAKOUT"]
        & df["BREAKOUT_WITHIN_5_PERCENT"]
    )
    df["BUY_SIGNAL"] = mandatory & (df["QUALITY_SCORE"] >= 9)

    df["Stock"] = stock
    df["Next Date"] = df["Date"].shift(-1)
    df["Next Open"] = df["Open"].shift(-1)
    return df


def sheet_profit_breakdown(planned_investment: Decimal) -> dict:
    """Reproduce the user's sheet: calculate at full precision, round for display."""
    target_value_exact = planned_investment * (Decimal("1") + TARGET_PCT)
    profit_exact = target_value_exact - planned_investment
    charges_exact = (planned_investment + target_value_exact) * CHARGES_RATE
    remain_profit_exact = profit_exact - charges_exact
    tax_exact = remain_profit_exact * TAX_RATE
    profit_after_tax_exact = remain_profit_exact - tax_exact
    self_dividend_exact = profit_after_tax_exact * SELF_DIVIDEND_SHARE
    growth_exact = profit_after_tax_exact - self_dividend_exact
    return {
        "planned_target_value": money(target_value_exact),
        "planned_profit": money(profit_exact),
        "planned_charges": money(charges_exact),
        "planned_remain_profit": money(remain_profit_exact),
        "planned_tax": money(tax_exact),
        "planned_profit_after_tax": money(profit_after_tax_exact),
        "self_dividend": money(self_dividend_exact),
        "growth_amount": money(growth_exact),
    }


def ceil_shares(investment_size: Decimal, entry_price: float) -> int:
    if not np.isfinite(entry_price) or entry_price <= 0:
        return 0
    # A tiny epsilon avoids rounding 103.00000000000001 to 104 due to float noise.
    return int(math.ceil(float(investment_size) / float(entry_price) - 1e-12))


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    files = sorted(glob.glob(os.path.join(INPUT_DIR, "*_NS_daily.csv")))
    if not files:
        raise FileNotFoundError(
            f"No *_NS_daily.csv files found in '{INPUT_DIR}'. "
            "Keep the 10 historical CSV files in that folder."
        )

    stock_frames = {}
    signal_rows = []
    date_errors = []

    for path in files:
        stock = os.path.basename(path).replace("_NS_daily.csv", "")
        try:
            df = load_stock_file(path)
            if df.empty:
                raise ValueError("no completed daily rows")
            stock_frames[stock] = df.set_index("Date", drop=False)

            buys = df.loc[df["BUY_SIGNAL"] & df["Next Date"].notna() & df["Next Open"].notna()]
            for _, row in buys.iterrows():
                signal_rows.append({
                    "Stock": stock,
                    "Signal Date": row["Date"],
                    "Entry Date": row["Next Date"],
                    "Entry Open": float(row["Next Open"]),
                    "Quality Score": int(row["QUALITY_SCORE"]),
                    "Signal Close": float(row["Close"]),
                })
            print(f"{stock}: {len(buys)} historical BUY signals")
        except Exception as exc:
            date_errors.append({"Stock": stock, "Error": str(exc)})
            print(f"ERROR {stock}: {exc}")

    if not stock_frames:
        raise RuntimeError("No stock files could be processed.")

    signals = pd.DataFrame(signal_rows)
    if signals.empty:
        signals = pd.DataFrame(columns=[
            "Stock", "Signal Date", "Entry Date", "Entry Open",
            "Quality Score", "Signal Close"
        ])
        selected = signals.copy()
    else:
        signals["Signal Date"] = pd.to_datetime(signals["Signal Date"])
        signals["Entry Date"] = pd.to_datetime(signals["Entry Date"])
        # One candidate per signal day: highest score; alphabetical symbol on exact ties.
        selected = (
            signals.sort_values(
                ["Signal Date", "Quality Score", "Stock"],
                ascending=[True, False, True],
                kind="mergesort",
            )
            .drop_duplicates("Signal Date", keep="first")
            .sort_values("Entry Date")
            .reset_index(drop=True)
        )

    # Daily market calendar: union of available dates across the selected CSV files.
    all_dates = sorted(set().union(*[
        set(frame.index.tolist()) for frame in stock_frames.values()
    ]))
    selected_by_entry = {
        pd.Timestamp(row["Entry Date"]): row
        for _, row in selected.iterrows()
    }

    cash = INITIAL_CAPITAL
    planned_investment = FIRST_INVESTMENT_SIZE
    successful_buy_count = 0
    self_dividend_total = Decimal("0.00")
    growth_total = Decimal("0.00")
    open_positions = []
    trade_log = []
    daily_ledger = []

    for day in all_dates:
        day = pd.Timestamp(day)
        day_buys = []

        # Entry at today's Open. Prior-day target exits are already in cash;
        # today's intraday target exits are processed after today's Open entry.
        candidate = selected_by_entry.get(day)
        if candidate is not None:
            stock = candidate["Stock"]
            frame = stock_frames.get(stock)
            if frame is not None and day in frame.index:
                market_row = frame.loc[day]
                entry_price = float(market_row["Open"])
                if np.isfinite(entry_price) and entry_price > 0:
                    quantity = ceil_shares(planned_investment, entry_price)
                    actual_cost = money(Decimal(str(entry_price)) * quantity)
                    if quantity > 0 and cash >= actual_cost:
                        sheet = sheet_profit_breakdown(planned_investment)
                        target_price = float(
                            Decimal(str(entry_price)) * (Decimal("1") + TARGET_PCT)
                        )
                        successful_buy_count += 1
                        position = {
                            "Trade No": successful_buy_count,
                            "Stock": stock,
                            "Signal Date": pd.Timestamp(candidate["Signal Date"]),
                            "Entry Date": day,
                            "Entry Price": entry_price,
                            "Quantity": quantity,
                            "Investment Row": successful_buy_count,
                            "Planned Investment": planned_investment,
                            "Actual Buy Cost": actual_cost,
                            "Target Price": target_price,
                            "Sheet Growth Amount": sheet["growth_amount"],
                            "Sheet Self Dividend": sheet["self_dividend"],
                        }
                        cash -= actual_cost
                        open_positions.append(position)
                        day_buys.append(position)
                        planned_investment = money(
                            planned_investment + sheet["growth_amount"]
                        )
                    else:
                        print(
                            f"SKIP {day.date()} {stock}: needs {actual_cost}, "
                            f"cash available {cash}; signal is not carried forward."
                        )

        # Check all open positions against today's High. Any proceeds are released
        # after today's Open and can fund only a later trading day's entry.
        still_open = []
        for pos in open_positions:
            frame = stock_frames.get(pos["Stock"])
            if frame is None or day not in frame.index:
                still_open.append(pos)
                continue

            market_row = frame.loc[day]
            day_high = float(market_row["High"])
            day_close = float(market_row["Close"])

            if day_high >= pos["Target Price"]:
                sheet = sheet_profit_breakdown(pos["Planned Investment"])
                cash_returned = money(
                    pos["Actual Buy Cost"] + sheet["growth_amount"]
                )
                cash += cash_returned
                self_dividend_total += sheet["self_dividend"]
                growth_total += sheet["growth_amount"]

                trade_log.append({
                    "Trade No": pos["Trade No"],
                    "Stock": pos["Stock"],
                    "Signal Date": pos["Signal Date"].date().isoformat(),
                    "Entry Date": pos["Entry Date"].date().isoformat(),
                    "Entry Price": round(pos["Entry Price"], 4),
                    "Quantity": pos["Quantity"],
                    "Actual Buy Cost": float(pos["Actual Buy Cost"]),
                    "Target Price": round(pos["Target Price"], 4),
                    "Exit Date": day.date().isoformat(),
                    "Exit Price (model)": round(pos["Target Price"], 4),
                    "Holding Calendar Days": (day - pos["Entry Date"]).days,
                    "Investment Row": pos["Investment Row"],
                    "Planned Investment": float(pos["Planned Investment"]),
                    "Sheet Brokerage + Charges": float(sheet["planned_charges"]),
                    "Sheet Income Tax": float(sheet["planned_tax"]),
                    "Self Dividend": float(sheet["self_dividend"]),
                    "Growth Amount": float(sheet["growth_amount"]),
                    "Cash Returned (principal + growth)": float(cash_returned),
                    "Status": "TARGET HIT",
                })
            else:
                pos["Last Date"] = day
                pos["Last Close"] = day_close
                still_open.append(pos)

        open_positions = still_open

        deployed = sum((p["Actual Buy Cost"] for p in open_positions), Decimal("0.00"))
        market_value = Decimal("0.00")
        for p in open_positions:
            if "Last Close" in p:
                market_value += money(Decimal(str(p["Last Close"])) * p["Quantity"])
            else:
                market_value += p["Actual Buy Cost"]

        daily_ledger.append({
            "Date": day.date().isoformat(),
            "BUY Signal Selected": candidate["Stock"] if candidate is not None else "",
            "BUY Executed Today": ", ".join(p["Stock"] for p in day_buys),
            "Available Cash End Of Day": float(money(cash)),
            "Open Positions": len(open_positions),
            "Open Position Cost": float(money(deployed)),
            "Open Position Market Value": float(money(market_value)),
            "Cumulative Self Dividend": float(money(self_dividend_total)),
            "Cumulative Growth Added": float(money(growth_total)),
            "Next Planned Investment Size": float(planned_investment),
        })

    # Open positions at the end are not sold; no forced exit at the end date.
    open_rows = []
    for pos in open_positions:
        frame = stock_frames[pos["Stock"]]
        last_row = frame.iloc[-1]
        last_close = float(last_row["Close"])
        open_rows.append({
            "Trade No": pos["Trade No"],
            "Stock": pos["Stock"],
            "Signal Date": pos["Signal Date"].date().isoformat(),
            "Entry Date": pos["Entry Date"].date().isoformat(),
            "Entry Price": round(pos["Entry Price"], 4),
            "Quantity": pos["Quantity"],
            "Actual Buy Cost": float(pos["Actual Buy Cost"]),
            "Target Price": round(pos["Target Price"], 4),
            "Last Available Date": pd.Timestamp(last_row["Date"]).date().isoformat(),
            "Last Close": round(last_close, 4),
            "Unrealized Value (not booked)": round(last_close * pos["Quantity"], 2),
            "Investment Row": pos["Investment Row"],
            "Planned Investment": float(pos["Planned Investment"]),
            "Status": "OPEN - WAITING FOR TARGET",
        })

    summary = {
        "Simulation Type": "Historical educational backtest",
        "Data Start Date": min(frame["Date"].min() for frame in stock_frames.values()).date().isoformat(),
        "Data End Date": max(frame["Date"].max() for frame in stock_frames.values()).date().isoformat(),
        "Stocks Processed": len(stock_frames),
        "Total BUY Signals Across Stocks": len(signals),
        "Selected Daily Signals": len(selected),
        "Successful BUY Trades": successful_buy_count,
        "Completed Target Trades": len(trade_log),
        "Open Positions At End": len(open_positions),
        "Initial Capital": float(INITIAL_CAPITAL),
        "Available Cash At End": float(money(cash)),
        "Cumulative Growth Added To Capital": float(money(growth_total)),
        "Cumulative Self Dividend (separate)": float(money(self_dividend_total)),
        "Next Planned Investment Size": float(planned_investment),
        "Open Position Market Value (unrealized)": float(money(market_value)),
        "Skipped Signals Due To Insufficient Cash": max(0, len(selected) - successful_buy_count),
        "Stop Loss": "None",
        "Time Exit": "None",
        "Target": "6.28%",
        "Whole Share Rule": "Round quantity UP; buy only if full actual cost is within available cash",
        "Skipped Signal Rule": "Skipped signal is discarded; wait for a fresh next-day BUY signal",
    }

    pd.DataFrame([summary]).to_csv(
        os.path.join(OUTPUT_DIR, "backtest_summary.csv"), index=False
    )
    pd.DataFrame(trade_log).to_csv(
        os.path.join(OUTPUT_DIR, "trade_log.csv"), index=False
    )
    pd.DataFrame(open_rows).to_csv(
        os.path.join(OUTPUT_DIR, "open_positions.csv"), index=False
    )
    pd.DataFrame(daily_ledger).to_csv(
        os.path.join(OUTPUT_DIR, "daily_capital.csv"), index=False
    )
    selected_out = selected.copy()
    if not selected_out.empty:
        for col in ["Signal Date", "Entry Date"]:
            selected_out[col] = pd.to_datetime(selected_out[col]).dt.strftime("%Y-%m-%d")
    selected_out.to_csv(
        os.path.join(OUTPUT_DIR, "selected_daily_signals.csv"), index=False
    )
    pd.DataFrame(date_errors).to_csv(
        os.path.join(OUTPUT_DIR, "file_errors.csv"), index=False
    )

    print("\n========== BACKTEST SUMMARY ==========")
    for key, value in summary.items():
        print(f"{key}: {value}")
    print(f"\nReports saved in: {OUTPUT_DIR}/")


if __name__ == "__main__":
    main()
