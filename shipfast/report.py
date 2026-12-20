"""T8: carrier report."""
from __future__ import annotations

import datetime as dt

import pandas as pd

REPORT_COLUMNS = ["carrier_code", "carrier_name", "shipments", "delivered", "on_time_rate",
                  "avg_transit_hours", "revenue_usd"]


def _as_date(value) -> dt.date:
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    raise ValueError(f"Unsupported created_at value: {value!r}")


def carrier_report(clean: pd.DataFrame, metrics: pd.DataFrame, carriers: list[dict], get_rate) -> pd.DataFrame:
    """T8. One row per carrier in carriers.json, sorted by carrier_code. get_rate(date, currency) -> float."""
    if clean.empty:
        merged = pd.DataFrame(columns=list(clean.columns) + ["delivered_at", "transit_hours", "on_time"])
    else:
        active = clean[clean["status"] != "cancelled"]
        merged = active.merge(
            metrics[["shipment_id", "delivered_at", "transit_hours", "on_time"]],
            on="shipment_id",
            how="left",
        )

    rows: list[dict] = []
    sorted_carriers = sorted(carriers, key=lambda c: str(c["code"]).strip().upper())

    for carrier in sorted_carriers:
        code = str(carrier["code"]).strip().upper()
        name = str(carrier["name"])
        sub = merged[merged["carrier_code"] == code] if not merged.empty else merged

        shipments = int(len(sub))
        if shipments == 0:
            rows.append(
                {
                    "carrier_code": code,
                    "carrier_name": name,
                    "shipments": 0,
                    "delivered": 0,
                    "on_time_rate": None,
                    "avg_transit_hours": None,
                    "revenue_usd": 0.0,
                }
            )
            continue

        delivered = int(sub["delivered_at"].notna().sum())

        on_time_vals = [bool(v) for v in sub["on_time"] if pd.notna(v)]
        on_time_rate = round(sum(on_time_vals) / len(on_time_vals), 4) if on_time_vals else None

        transit_vals = [float(v) for v in sub["transit_hours"] if pd.notna(v)]
        avg_transit_hours = round(sum(transit_vals) / len(transit_vals), 2) if transit_vals else None

        total_usd = 0.0
        for cost, created_at, currency in zip(sub["cost"], sub["created_at"], sub["currency"]):
            rate = float(get_rate(_as_date(created_at), str(currency)))
            total_usd += float(cost) / rate
        revenue_usd = round(total_usd, 2)

        rows.append(
            {
                "carrier_code": code,
                "carrier_name": name,
                "shipments": shipments,
                "delivered": delivered,
                "on_time_rate": on_time_rate,
                "avg_transit_hours": avg_transit_hours,
                "revenue_usd": revenue_usd,
            }
        )

    return pd.DataFrame(rows, columns=REPORT_COLUMNS)
