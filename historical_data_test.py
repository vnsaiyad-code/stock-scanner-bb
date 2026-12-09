"""Educational 10-year daily-history download test for a small NSE sample.

This is separate from scanner.py and does not place orders or change the
existing scanner workflow. It downloads historical OHLCV data for inspection.
"""
from pathlib import Path
from datetime import date, timedelta
import time

import pandas as pd
import yfinance as yf

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "historical_data_test"
SUMMARY_FILE = OUTPUT_DIR / "download_summary.csv"

# Small sample only; expand to the full universe after validating data quality.
SAMPLE_STOCKS = [
    "RELIANCE.NS",
    "TCS.NS",
    "HDFCBANK.NS",
    "ICICIBANK.NS",
    "INFY.NS",
    "ITC.NS",
    "SBIN.NS",
    "LT.NS",
    "BHARTIARTL.NS",
    "AXISBANK.NS",
]

END_DATE = date.today() + timedelta(days=1)  # yfinance end date is exclusive
START_DATE = END_DATE - timedelta(days=365 * 10 + 3)  # buffer for leap years
REQUIRED_COLUMNS = ["Open", "High", "Low", "Close", "Volume"]


def flatten_columns(frame: pd.DataFrame) -> pd.DataFrame:
    if isinstance(frame.columns, pd.MultiIndex):
        frame.columns = frame.columns.get_level_values(0)
    return frame


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    summary = []

    print(f"Historical daily data test: {START_DATE} to {END_DATE - timedelta(days=1)}")
    print("Educational data download only; existing scanner is not modified.")

    for ticker in SAMPLE_STOCKS:
        print(f"Downloading {ticker} ...")
        row = {
            "Ticker": ticker,
            "Start Date Requested": START_DATE.isoformat(),
            "End Date Requested": (END_DATE - timedelta(days=1)).isoformat(),
            "Rows": 0,
            "First Date": "",
            "Last Date": "",
            "Missing OHLCV Rows": "",
            "Status": "FAILED",
            "Message": "",
        }
        try:
            data = yf.download(
                ticker,
                start=START_DATE.isoformat(),
                end=END_DATE.isoformat(),
                interval="1d",
                auto_adjust=False,
                actions=True,
                progress=False,
                threads=False,
                timeout=30,
            )
            data = flatten_columns(data)

            if data.empty:
                row["Message"] = "No data returned"
            else:
                missing_cols = [c for c in REQUIRED_COLUMNS if c not in data.columns]
                if missing_cols:
                    row["Message"] = "Missing columns: " + ", ".join(missing_cols)
                else:
                    data = data.sort_index()
                    missing_rows = int(data[REQUIRED_COLUMNS].isna().any(axis=1).sum())
                    safe_ticker = ticker.replace(".", "_")
                    data.to_csv(OUTPUT_DIR / f"{safe_ticker}_daily.csv")
                    row.update({
                        "Rows": int(len(data)),
                        "First Date": str(data.index.min().date()),
                        "Last Date": str(data.index.max().date()),
                        "Missing OHLCV Rows": missing_rows,
                        "Status": "OK" if missing_rows == 0 else "OK_WITH_MISSING_ROWS",
                        "Message": "Saved CSV",
                    })
        except Exception as exc:
            row["Message"] = f"{type(exc).__name__}: {exc}"[:500]

        summary.append(row)
        print(f"  {row['Status']}: {row['Rows']} rows; {row['Message']}")
        time.sleep(1)  # reduce request bursts

    pd.DataFrame(summary).to_csv(SUMMARY_FILE, index=False)
    print(f"\nSummary saved to: {SUMMARY_FILE}")
    print(f"Individual CSV files saved in: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
