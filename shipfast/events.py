"""T5–T6: tracking events and delivery metrics."""
from __future__ import annotations

import datetime as dt
import json
import pathlib

import pandas as pd

from .parsing import parse_datetime

EVENT_COLUMNS = ["event_id", "shipment_id", "type", "ts"]
METRICS_COLUMNS = ["shipment_id", "delivered_at", "transit_hours", "on_time"]


def _to_py_datetime(value) -> dt.datetime | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    if isinstance(value, dt.datetime):
        return value
    return parse_datetime(str(value))


def _to_py_date(value) -> dt.date | None:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    raise ValueError(f"Unsupported date value: {value!r}")


def read_events(folder) -> tuple[pd.DataFrame, dict]:
    """T5. Read every *.jsonl file in folder -> (events DataFrame, stats dict)."""
    folder_path = pathlib.Path(folder)
    files = sorted(folder_path.glob("*.jsonl"), key=lambda p: p.name)

    lines_count = 0
    bad_lines = 0
    duplicates = 0
    seen_ids: set[str] = set()
    rows: list[dict] = []

    for path in files:
        with path.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                if not raw_line.strip():
                    continue
                lines_count += 1
                try:
                    obj = json.loads(raw_line)
                except json.JSONDecodeError:
                    bad_lines += 1
                    continue

                if not isinstance(obj, dict):
                    bad_lines += 1
                    continue

                missing_or_empty = False
                for key in ("event_id", "shipment_id", "type", "ts"):
                    if key not in obj:
                        missing_or_empty = True
                        break
                    val = obj[key]
                    if val is None or (isinstance(val, str) and not val.strip()):
                        missing_or_empty = True
                        break
                if missing_or_empty:
                    bad_lines += 1
                    continue

                try:
                    ts = parse_datetime(obj["ts"])
                except ValueError:
                    bad_lines += 1
                    continue
                if ts is None:
                    bad_lines += 1
                    continue

                event_id = str(obj["event_id"]).strip()
                shipment_id = str(obj["shipment_id"]).strip()
                event_type = str(obj["type"]).strip()
                if not event_id or not shipment_id or not event_type:
                    bad_lines += 1
                    continue

                if event_id in seen_ids:
                    duplicates += 1
                    continue
                seen_ids.add(event_id)

                rows.append(
                    {
                        "event_id": event_id,
                        "shipment_id": shipment_id,
                        "type": event_type,
                        "ts": ts,
                    }
                )

    events_df = pd.DataFrame(rows, columns=EVENT_COLUMNS)
    if not events_df.empty:
        events_df = events_df.sort_values(["ts", "event_id"], kind="mergesort").reset_index(drop=True)

    stats = {
        "files": len(files),
        "lines": lines_count,
        "bad_lines": bad_lines,
        "duplicates": duplicates,
        "events": len(events_df),
    }
    return events_df, stats


def delivery_metrics(clean: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    """T6. One row per clean shipment: shipment_id, delivered_at, transit_hours, on_time."""
    if clean.empty:
        return pd.DataFrame(columns=METRICS_COLUMNS)

    delivered_by_sid: dict[str, list[dt.datetime]] = {}
    if not events.empty:
        deliv = events[events["type"] == "delivered"]
        for sid, ts in zip(deliv["shipment_id"], deliv["ts"]):
            py_ts = _to_py_datetime(ts)
            if py_ts is not None:
                delivered_by_sid.setdefault(str(sid), []).append(py_ts)

    rows: list[dict] = []
    for rec in clean.to_dict(orient="records"):
        sid = str(rec["shipment_id"])
        status = str(rec["status"]).strip().lower()
        created_at = _to_py_datetime(rec["created_at"])
        promised_date = _to_py_date(rec.get("promised_date"))

        if status == "cancelled" or created_at is None:
            delivered_at = None
            transit_hours = None
            on_time = None
        else:
            candidates = [ts for ts in delivered_by_sid.get(sid, ()) if ts >= created_at]
            if candidates:
                delivered_at = min(candidates)
                transit_hours = round((delivered_at - created_at).total_seconds() / 3600.0, 2)
                on_time = None if promised_date is None else (delivered_at.date() <= promised_date)
            else:
                delivered_at = None
                transit_hours = None
                on_time = None

        rows.append(
            {
                "shipment_id": sid,
                "delivered_at": delivered_at,
                "transit_hours": transit_hours,
                "on_time": on_time,
            }
        )

    metrics_df = pd.DataFrame(rows, columns=METRICS_COLUMNS)
    if not metrics_df.empty:
        metrics_df = metrics_df.sort_values("shipment_id", kind="mergesort").reset_index(drop=True)
    return metrics_df
