"""T4: shipment cleaning."""
from __future__ import annotations

import json
import pathlib

import pandas as pd

from .parsing import normalize_phone, parse_amount, parse_date, parse_datetime, parse_weight  # noqa: F401

CLEAN_COLUMNS = ["shipment_id", "customer_phone", "carrier_code", "origin_city", "dest_city", "created_at",
                 "promised_date", "weight_kg", "cost", "currency", "status", "updated_at"]


def load_reference(data_dir) -> tuple[list[dict], dict]:
    """Given: returns (carriers, cities) from carriers.json and cities.json."""
    d = pathlib.Path(data_dir)
    carriers = json.loads((d / "carriers.json").read_text(encoding="utf-8"))["carriers"]
    cities = json.loads((d / "cities.json").read_text(encoding="utf-8"))
    return carriers, cities


def read_shipments(path) -> pd.DataFrame:
    """Given: every column as a string, empty cells as "" (not NaN)."""
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")


def clean_shipments(raw: pd.DataFrame, carriers: list[dict], cities: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """T4. Returns (clean, rejects). See TASKS.md for the exact rules, columns and order."""
    valid_carriers = {
        str(c["code"]).strip().upper()
        for c in carriers
        if c.get("code") is not None
    }

    city_lookup: dict[str, str] = {}
    for canonical, aliases in cities.items():
        city_lookup[canonical.strip().casefold()] = canonical
        for alias in aliases:
            city_lookup[str(alias).strip().casefold()] = canonical

    valid_statuses = {"created", "in_transit", "delivered", "cancelled", "lost"}

    reject_rows: list[dict] = []
    latest_by_id: dict[str, tuple[object, int, dict]] = {}

    records = raw.to_dict(orient="records")
    for row_num, rec in enumerate(records, start=1):
        sid = str(rec.get("shipment_id", "")).strip()
        if not sid:
            reject_rows.append({"row": row_num, "shipment_id": "", "reason": "MISSING_ID"})
            continue

        updated_at = parse_datetime(str(rec.get("updated_at", "")))
        if updated_at is None:
            raise ValueError(f"Missing updated_at at row {row_num} for {sid}")

        prev = latest_by_id.get(sid)
        if prev is None or (updated_at, row_num) > (prev[0], prev[1]):
            latest_by_id[sid] = (updated_at, row_num, rec)

    clean_rows: list[dict] = []
    for sid, (updated_at, row_num, rec) in latest_by_id.items():
        # 1. BAD_DATE
        try:
            created_at = parse_datetime(str(rec.get("created_at", "")))
            promised_date = parse_date(str(rec.get("promised_date", "")))
        except ValueError:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "BAD_DATE"})
            continue
        if created_at is None:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "BAD_DATE"})
            continue

        # 2. BAD_WEIGHT
        try:
            weight_kg = parse_weight(str(rec.get("weight_kg", "")))
        except ValueError:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "BAD_WEIGHT"})
            continue
        if weight_kg is None or weight_kg <= 0:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "BAD_WEIGHT"})
            continue

        # 3. BAD_COST
        try:
            cost = parse_amount(str(rec.get("cost", "")))
        except ValueError:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "BAD_COST"})
            continue
        if cost is None or cost <= 0:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "BAD_COST"})
            continue

        # 4. UNKNOWN_CARRIER
        carrier_code = str(rec.get("carrier_code", "")).strip().upper()
        if carrier_code not in valid_carriers:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "UNKNOWN_CARRIER"})
            continue

        # 5. UNKNOWN_CITY
        origin_raw = str(rec.get("origin_city", "")).strip().casefold()
        dest_raw = str(rec.get("dest_city", "")).strip().casefold()
        origin_city = city_lookup.get(origin_raw)
        dest_city = city_lookup.get(dest_raw)
        if origin_city is None or dest_city is None:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "UNKNOWN_CITY"})
            continue

        # 6. BAD_STATUS
        status = str(rec.get("status", "")).strip().lower().replace("-", "_").replace(" ", "_")
        if status == "canceled":
            status = "cancelled"
        if status not in valid_statuses:
            reject_rows.append({"row": row_num, "shipment_id": sid, "reason": "BAD_STATUS"})
            continue

        clean_rows.append(
            {
                "shipment_id": sid,
                "customer_phone": normalize_phone(rec.get("customer_phone", "")),
                "carrier_code": carrier_code,
                "origin_city": origin_city,
                "dest_city": dest_city,
                "created_at": created_at,
                "promised_date": promised_date,
                "weight_kg": weight_kg,
                "cost": cost,
                "currency": str(rec.get("currency", "")).strip().upper(),
                "status": status,
                "updated_at": updated_at,
            }
        )

    clean_df = pd.DataFrame(clean_rows, columns=CLEAN_COLUMNS)
    if not clean_df.empty:
        clean_df = clean_df.sort_values("shipment_id", kind="mergesort").reset_index(drop=True)

    rejects_df = pd.DataFrame(reject_rows, columns=["row", "shipment_id", "reason"])
    if rejects_df.empty:
        rejects_df = rejects_df.astype({"row": "int64"})
    else:
        rejects_df["row"] = rejects_df["row"].astype(int)
        rejects_df = rejects_df.sort_values("row", kind="mergesort").reset_index(drop=True)

    return clean_df, rejects_df
