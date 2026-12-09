"""
Educational historical-data downloader for the Nifty 500 list.
Input: ind_nifty500list.csv (must contain a Symbol column)
Output: historical_data_nifty500/<SYMBOL>_NS_daily.csv
Source: Yahoo Finance via yfinance. This is not an official exchange data feed.
"""
import time
from pathlib import Path

import pandas as pd
import yfinance as yf

INPUT_FILE = Path("ind_nifty500list.csv")
OUTPUT_DIR = Path("historical_data_nifty500")
PERIOD = "10y"
INTERVAL = "1d"

def main():
    if not INPUT_FILE.exists():
        raise FileNotFoundError(f"Missing input file: {INPUT_FILE}")

    stocks = pd.read_csv(INPUT_FILE)
    if "Symbol" not in stocks.columns:
        raise ValueError("CSV must contain a 'Symbol' column.")

    symbols = (
        stocks["Symbol"].dropna().astype(str).str.strip()
        .loc[lambda s: s.ne("")]
        .drop_duplicates()
        .tolist()
    )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    success, empty, errors = [], [], []

    print(f"Starting download: {len(symbols)} symbols | {PERIOD} | {INTERVAL}")

    for number, symbol in enumerate(symbols, start=1):
        ticker = f"{symbol}.NS"
        output_file = OUTPUT_DIR / f"{symbol}_NS_daily.csv"

        try:
            data = yf.Ticker(ticker).history(
                period=PERIOD,
                interval=INTERVAL,
                auto_adjust=False,
                actions=True,
                repair=True,
            )

            if data is None or data.empty:
                empty.append(symbol)
                print(f"[{number}/{len(symbols)}] EMPTY: {ticker}")
                continue

            data = data.reset_index()
            if "Date" not in data.columns and "Datetime" in data.columns:
                data = data.rename(columns={"Datetime": "Date"})

            # Keep the standard OHLCV columns and corporate-action fields if returned.
            preferred = [
                "Date", "Open", "High", "Low", "Close",
                "Adj Close", "Volume", "Dividends", "Stock Splits"
            ]
            columns = [c for c in preferred if c in data.columns]
            data = data[columns].copy()

            required = {"Date", "Open", "High", "Low", "Close", "Volume"}
            missing = required - set(data.columns)
            if missing:
                raise ValueError(f"Missing required columns: {sorted(missing)}")

            data = data.dropna(subset=["Date", "Open", "High", "Low", "Close"])
            data = data.sort_values("Date").drop_duplicates(subset=["Date"])
            data.to_csv(output_file, index=False)

            success.append({
                "Symbol": symbol,
                "Ticker": ticker,
                "Rows": len(data),
                "First Date": str(pd.to_datetime(data["Date"]).min().date()),
                "Last Date": str(pd.to_datetime(data["Date"]).max().date()),
                "File": str(output_file),
            })
            print(f"[{number}/{len(symbols)}] OK: {ticker} ({len(data)} rows)")

        except Exception as exc:
            errors.append({"Symbol": symbol, "Ticker": ticker, "Error": str(exc)})
            print(f"[{number}/{len(symbols)}] ERROR: {ticker}: {exc}")

        # Be gentle with the public data endpoint.
        time.sleep(0.4)

    pd.DataFrame(success).to_csv(OUTPUT_DIR / "download_summary.csv", index=False)
    pd.DataFrame({"Symbol": empty}).to_csv(OUTPUT_DIR / "empty_symbols.csv", index=False)
    pd.DataFrame(errors, columns=["Symbol", "Ticker", "Error"]).to_csv(
        OUTPUT_DIR / "download_errors.csv", index=False
    )

    print("\nDOWNLOAD COMPLETE")
    print(f"Successful: {len(success)}")
    print(f"Empty: {len(empty)}")
    print(f"Errors: {len(errors)}")
    print(f"Output folder: {OUTPUT_DIR}")

if __name__ == "__main__":
    main()
