"""T10: the pipeline.

    python -m shipfast.main --data data --out out --api-url http://localhost:8000 --api-key dev-key [--dsn ...]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys
from decimal import Decimal

import pandas as pd

from .api import ApiClient
from .cleaning import CLEAN_COLUMNS, clean_shipments, load_reference, read_shipments
from .events import METRICS_COLUMNS, delivery_metrics, read_events
from .load import load_shipments
from .report import REPORT_COLUMNS, carrier_report


def _fmt_dt(value) -> str:
    if value is None or pd.isna(value):
        return ""
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _fmt_date(value) -> str:
    if value is None or pd.isna(value):
        return ""
    if isinstance(value, pd.Timestamp):
        value = value.date()
    elif isinstance(value, dt.datetime):
        value = value.date()
    return value.strftime("%Y-%m-%d")


def _fmt_float(value, decimals: int) -> str:
    if value is None or pd.isna(value):
        return ""
    return f"{float(value):.{decimals}f}"


def _fmt_decimal(value, decimals: int) -> str:
    if value is None or pd.isna(value):
        return ""
    if isinstance(value, Decimal):
        return f"{value:.{decimals}f}"
    return f"{Decimal(str(value)):.{decimals}f}"


def _fmt_bool(value) -> str:
    if value is None or pd.isna(value):
        return ""
    return "true" if bool(value) else "false"


def _write_clean_csv(clean: pd.DataFrame, path: pathlib.Path) -> None:
    out = clean.copy()
    if not out.empty:
        out["customer_phone"] = out["customer_phone"].map(lambda v: "" if v is None or pd.isna(v) else str(v))
        out["created_at"] = out["created_at"].map(_fmt_dt)
        out["promised_date"] = out["promised_date"].map(_fmt_date)
        out["weight_kg"] = out["weight_kg"].map(lambda v: _fmt_float(v, 3))
        out["cost"] = out["cost"].map(lambda v: _fmt_decimal(v, 2))
        out["updated_at"] = out["updated_at"].map(_fmt_dt)
    out.to_csv(path, index=False, columns=CLEAN_COLUMNS)


def _write_metrics_csv(metrics: pd.DataFrame, path: pathlib.Path) -> None:
    out = metrics.copy()
    if not out.empty:
        out["delivered_at"] = out["delivered_at"].map(_fmt_dt)
        out["transit_hours"] = out["transit_hours"].map(lambda v: _fmt_float(v, 2))
        out["on_time"] = out["on_time"].map(_fmt_bool)
    out.to_csv(path, index=False, columns=METRICS_COLUMNS)


def _write_report_csv(report: pd.DataFrame, path: pathlib.Path) -> None:
    out = report.copy()
    if not out.empty:
        out["on_time_rate"] = out["on_time_rate"].map(lambda v: _fmt_float(v, 4))
        out["avg_transit_hours"] = out["avg_transit_hours"].map(lambda v: _fmt_float(v, 2))
        out["revenue_usd"] = out["revenue_usd"].map(lambda v: _fmt_float(v, 2))
    out.to_csv(path, index=False, columns=REPORT_COLUMNS)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--api-url", required=True)
    ap.add_argument("--api-key", required=True)
    ap.add_argument("--dsn", help="optional: also load the clean shipments into PostgreSQL")
    a = ap.parse_args(argv)

    data_dir = pathlib.Path(a.data)
    out_dir = pathlib.Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    carriers, cities = load_reference(data_dir)
    raw = read_shipments(data_dir / "shipments.csv")
    clean, rejects = clean_shipments(raw, carriers, cities)

    events, event_stats = read_events(data_dir / "events")
    metrics = delivery_metrics(clean, events)

    client = ApiClient(a.api_url, a.api_key)
    report = carrier_report(clean, metrics, carriers, client.get_rate)
    customers = client.get_all_customers()

    if a.dsn:
        load_shipments(clean, a.dsn)

    _write_clean_csv(clean, out_dir / "clean_shipments.csv")
    rejects.to_csv(out_dir / "rejects.csv", index=False, columns=["row", "shipment_id", "reason"])
    _write_metrics_csv(metrics, out_dir / "delivery_metrics.csv")
    _write_report_csv(report, out_dir / "carrier_report.csv")

    rejects_by_reason = {
        str(reason): int(count)
        for reason, count in rejects["reason"].value_counts().items()
        if int(count) > 0
    }
    summary = {
        "rows_read": int(len(raw)),
        "clean": int(len(clean)),
        "rejected": int(len(rejects)),
        "rejects_by_reason": rejects_by_reason,
        "events": event_stats,
        "customers": int(len(customers)),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
