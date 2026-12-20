"""Comprehensive unit and integration tests for ShipFast Week 2."""
from __future__ import annotations

import datetime as dt
import json
import threading
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
import requests

from mock_api.server import make_server
from shipfast.api import ApiClient, ApiError
from shipfast.cleaning import CLEAN_COLUMNS, clean_shipments
from shipfast.events import METRICS_COLUMNS, delivery_metrics, read_events
from shipfast.load import DDL, load_shipments
from shipfast.main import main
from shipfast.parsing import normalize_phone, parse_amount, parse_date, parse_datetime, parse_weight
from shipfast.report import REPORT_COLUMNS, carrier_report


# ---------------------------------------------------------------------------
# T1–T3: Parsing
# ---------------------------------------------------------------------------


def test_parse_amount_rules():
    assert parse_amount(None) is None
    for empty in ("", "   ", "-", "n/a", "N/A", "na", "null", "NONE"):
        assert parse_amount(empty) is None

    assert parse_amount("125 000") == Decimal("125000.00")
    assert parse_amount("125\u00a0000\u202f") == Decimal("125000.00")
    assert parse_amount("1,250.50") == Decimal("1250.50")
    assert parse_amount("1.250,50") == Decimal("1250.50")
    assert parse_amount("12,50") == Decimal("12.50")
    assert parse_amount("12,5") == Decimal("12.50")
    assert parse_amount("125,000") == Decimal("125000.00")
    assert parse_amount("1.250.000") == Decimal("1250000.00")
    assert parse_amount("$12.50") == Decimal("12.50")
    assert parse_amount("98 000 so'm") == Decimal("98000.00")
    assert parse_amount("5000 som") == Decimal("5000.00")
    assert parse_amount("100 USD") == Decimal("100.00")
    assert parse_amount("3788.74 KZT") == Decimal("3788.74")
    assert parse_amount("-1 250,50") == Decimal("-1250.50")
    assert parse_amount("-$12.50") == Decimal("-12.50")
    assert parse_amount(42) == Decimal("42.00")
    assert parse_amount(Decimal("12.300")) == Decimal("12.30")
    assert parse_amount("-0.00") == Decimal("0.00")

    for bad in ("free", "12.3456", "1250,000", "1,23,456", Decimal("12.345"), True, 12.5):
        with pytest.raises(ValueError):
            parse_amount(bad)


def test_parse_datetime_and_date_rules():
    assert parse_datetime(None) is None
    assert parse_datetime("   ") is None
    assert parse_datetime("2026-11-03 14:22:05") == dt.datetime(2026, 11, 3, 14, 22, 5)
    assert parse_datetime("2026-11-03T14:22") == dt.datetime(2026, 11, 3, 14, 22)
    assert parse_datetime("03.11.2026 14:22") == dt.datetime(2026, 11, 3, 14, 22)
    assert parse_datetime("11/03/2026 14:22:30") == dt.datetime(2026, 11, 3, 14, 22, 30)
    # UTC and +03:00 converted to UTC+5 naive Tashkent time
    assert parse_datetime("2026-11-03T09:22:05Z") == dt.datetime(2026, 11, 3, 14, 22, 5)
    assert parse_datetime("2026-11-03T11:22:05+03:00") == dt.datetime(2026, 11, 3, 13, 22, 5)
    # Epoch seconds
    assert parse_datetime("1793697725") == (
        dt.datetime.fromtimestamp(1793697725, tz=dt.timezone.utc)
        .astimezone(dt.timezone(dt.timedelta(hours=5)))
        .replace(tzinfo=None)
    )
    assert parse_datetime("2026-11-03 14:22:05").tzinfo is None

    for bad in ("2026-11-03", "31.11.2026 10:00", "yesterday", "12345678"):
        with pytest.raises(ValueError):
            parse_datetime(bad)

    assert parse_date(None) is None
    assert parse_date("") is None
    assert parse_date("2026-11-05") == dt.date(2026, 11, 5)
    assert parse_date("05.11.2026") == dt.date(2026, 11, 5)
    assert parse_date("11/05/2026") == dt.date(2026, 11, 5)
    for bad in ("2026-11-05 10:00", "31.11.2026", "soon"):
        with pytest.raises(ValueError):
            parse_date(bad)


def test_parse_weight_and_phone_rules():
    assert parse_weight(None) is None
    assert parse_weight("  ") is None
    assert parse_weight("1.5") == 1.5
    assert parse_weight("1,5") == 1.5
    assert parse_weight("2.25 kg") == 2.25
    assert parse_weight("0.7KG") == 0.7
    assert parse_weight("1500g") == 1.5
    assert parse_weight("1234 g") == 1.234

    with pytest.raises(ValueError):
        parse_weight("2 lb")

    assert normalize_phone("+998 90 123 45 67") == "+998901234567"
    assert normalize_phone("90-123-45-67") == "+998901234567"
    assert normalize_phone("8 90 123-45-67") == "+998901234567"
    assert normalize_phone("n/a") is None
    assert normalize_phone("+1 555 123 4567") is None


# ---------------------------------------------------------------------------
# T4: Cleaning
# ---------------------------------------------------------------------------


def test_clean_shipments_dedup_and_reject_order():
    carriers = [{"code": "SWF", "name": "Swift Cargo"}]
    cities = {"Tashkent": ["toshkent"], "Samarkand": ["samarqand"]}
    rows = [
        # Row 1: missing id
        {
            "shipment_id": "  ", "customer_phone": "", "carrier_code": "SWF",
            "origin_city": "Tashkent", "dest_city": "Samarkand",
            "created_at": "2026-11-01 10:00", "promised_date": "",
            "weight_kg": "1", "cost": "100", "currency": "USD",
            "status": "created", "updated_at": "2026-11-01 10:00:00",
        },
        # Row 2: older valid version of SF-1
        {
            "shipment_id": "SF-1", "customer_phone": "901234567", "carrier_code": "swf",
            "origin_city": "toshkent", "dest_city": "Samarkand",
            "created_at": "2026-11-01 10:00", "promised_date": "",
            "weight_kg": "1", "cost": "100", "currency": "usd",
            "status": "created", "updated_at": "2026-11-01 10:00:00",
        },
        # Row 3: newer invalid version of SF-1 (latest wins -> rejected!)
        {
            "shipment_id": "SF-1", "customer_phone": "901234567", "carrier_code": "BAD",
            "origin_city": "Tashkent", "dest_city": "Samarkand",
            "created_at": "2026-11-01 10:00", "promised_date": "",
            "weight_kg": "0", "cost": "0", "currency": "USD",
            "status": "weird", "updated_at": "2026-11-02 10:00:00",
        },
        # Row 4: tie-breaker same updated_at -> row 5 wins
        {
            "shipment_id": "SF-2", "customer_phone": "bad", "carrier_code": "SWF",
            "origin_city": "Tashkent", "dest_city": "Samarkand",
            "created_at": "2026-11-01 10:00", "promised_date": "2026-11-03",
            "weight_kg": "1.5", "cost": "50", "currency": "usd",
            "status": "in_transit", "updated_at": "2026-11-01 12:00:00",
        },
        # Row 5: tie-breaker winner for SF-2
        {
            "shipment_id": "SF-2", "customer_phone": "90-123-45-67", "carrier_code": " swf ",
            "origin_city": "toshkent", "dest_city": "samarqand",
            "created_at": "2026-11-01 10:00", "promised_date": "2026-11-03",
            "weight_kg": "1500g", "cost": "$50.00", "currency": " usd ",
            "status": "Canceled", "updated_at": "2026-11-01 12:00:00",
        },
    ]
    raw = pd.DataFrame(rows)
    clean, rejects = clean_shipments(raw, carriers, cities)

    assert list(clean.columns) == CLEAN_COLUMNS
    assert len(clean) == 1
    row = clean.iloc[0]
    assert row["shipment_id"] == "SF-2"
    assert row["customer_phone"] == "+998901234567"
    assert row["carrier_code"] == "SWF"
    assert row["origin_city"] == "Tashkent"
    assert row["dest_city"] == "Samarkand"
    assert row["currency"] == "USD"
    assert row["status"] == "cancelled"
    assert row["weight_kg"] == 1.5
    assert row["cost"] == Decimal("50.00")

    assert rejects.to_dict(orient="records") == [
        {"row": 1, "shipment_id": "", "reason": "MISSING_ID"},
        {"row": 3, "shipment_id": "SF-1", "reason": "BAD_WEIGHT"},
    ]


# ---------------------------------------------------------------------------
# T5–T6: Events & Metrics
# ---------------------------------------------------------------------------


def test_read_events_and_delivery_metrics(tmp_path):
    (tmp_path / "ignore.txt").write_text("not jsonl\n", encoding="utf-8")
    (tmp_path / "2026-11-01.jsonl").write_text(
        "\n"
        '{"event_id": "E1", "shipment_id": "SF-1", "type": "delivered", "ts": "2026-11-01T04:00:00Z"}\n'
        '{"event_id": "E2", "shipment_id": "SF-1", "type": "delivered", "ts": "2026-11-02T10:00:00+05:00"}\n'
        "not json\n"
        "[1, 2, 3]\n"
        '{"event_id": "E3", "shipment_id": "", "type": "delivered", "ts": "2026-11-01T10:00:00+05:00"}\n',
        encoding="utf-8",
    )
    (tmp_path / "2026-11-02.jsonl").write_text(
        '{"event_id": "E2", "shipment_id": "SF-1", "type": "delivered", "ts": "2026-11-05T10:00:00+05:00"}\n'
        '{"event_id": "E4", "shipment_id": "SF-2", "type": "delivered", "ts": "2026-11-02T12:00:00+03:00"}\n',
        encoding="utf-8",
    )

    events, stats = read_events(tmp_path)
    assert stats == {"files": 2, "lines": 7, "bad_lines": 3, "duplicates": 1, "events": 3}
    assert list(events["event_id"]) == ["E1", "E2", "E4"]

    clean = pd.DataFrame([
        {
            "shipment_id": "SF-1",
            "created_at": dt.datetime(2026, 11, 1, 10, 0),
            "promised_date": dt.date(2026, 11, 2),
            "status": "in_transit",
        },
        {
            "shipment_id": "SF-2",
            "created_at": dt.datetime(2026, 11, 1, 10, 0),
            "promised_date": dt.date(2026, 11, 2),
            "status": "cancelled",
        },
        {
            "shipment_id": "SF-3",
            "created_at": dt.datetime(2026, 11, 1, 10, 0),
            "promised_date": None,
            "status": "created",
        },
    ])
    metrics = delivery_metrics(clean, events)
    assert list(metrics.columns) == METRICS_COLUMNS
    # E1 was at 09:00 Tashkent (< created_at 10:00), so E2 (2026-11-02 10:00) is chosen
    m1 = metrics.iloc[0]
    assert m1["delivered_at"].to_pydatetime() == dt.datetime(2026, 11, 2, 10, 0)
    assert m1["transit_hours"] == 24.0
    assert m1["on_time"] is True
    # SF-2 is cancelled -> None
    assert pd.isna(metrics.iloc[1]["delivered_at"])
    assert pd.isna(metrics.iloc[1]["transit_hours"])
    assert metrics.iloc[1]["on_time"] is None
    # SF-3 has no events
    assert pd.isna(metrics.iloc[2]["delivered_at"])


# ---------------------------------------------------------------------------
# T7–T8: ApiClient & Carrier Report
# ---------------------------------------------------------------------------


def test_api_client_retries_fallback_and_cache():
    sleeps: list[float] = []
    client = ApiClient("http://example.test", "secret", max_retries=2, backoff=0.5, sleep=sleeps.append)

    def make_resp(status, body=None, headers=None):
        r = MagicMock()
        r.status_code = status
        r.text = json.dumps(body or {})
        r.headers = headers or {}
        r.json.return_value = body
        return r

    # Test Retry-After and 500 retry
    responses = [
        make_resp(429, headers={"Retry-After": "1.5"}),
        make_resp(500),
        make_resp(200, {"ok": True}),
    ]
    with patch("shipfast.api.requests.get", side_effect=responses):
        assert client.get_json("/ping") == {"ok": True}
    assert sleeps == [1.5, 1.0]

    # Immediate fail on 401 without sleeping
    sleeps.clear()
    with patch("shipfast.api.requests.get", return_value=make_resp(401)):
        with pytest.raises(ApiError) as exc_info:
            client.get_json("/ping")
        assert exc_info.value.status == 401
    assert sleeps == []

    # Timeout exhaustion sets status=None
    sleeps.clear()
    with patch("shipfast.api.requests.get", side_effect=requests.Timeout("timed out")):
        with pytest.raises(ApiError) as exc_info:
            client.get_json("/ping")
        assert exc_info.value.status is None
    assert sleeps == [0.5, 1.0]

    # USD never makes a request
    with patch("shipfast.api.requests.get") as mocked_get:
        assert client.get_rate(dt.date(2026, 11, 8), "usd") == 1.0
        mocked_get.assert_not_called()

    # 404 fallback + cache
    calls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(params["date"])
        if params["date"] == "2026-11-08":
            return make_resp(404)
        return make_resp(200, {"rates": {"UZS": 12800.0}})

    with patch("shipfast.api.requests.get", side_effect=fake_get):
        assert client.get_rate(dt.date(2026, 11, 8), "UZS") == 12800.0
        assert client.get_rate(dt.date(2026, 11, 8), "UZS") == 12800.0
    assert calls == ["2026-11-08", "2026-11-07"]


def test_carrier_report_excludes_cancelled_and_keeps_empty_carriers():
    carriers = [
        {"code": "BRQ", "name": "Barq"},
        {"code": "SWF", "name": "Swift"},
    ]
    clean = pd.DataFrame([
        {
            "shipment_id": "SF-1", "carrier_code": "SWF", "status": "delivered",
            "created_at": dt.datetime(2026, 11, 1, 10, 0), "cost": Decimal("100.00"), "currency": "USD",
        },
        {
            "shipment_id": "SF-2", "carrier_code": "SWF", "status": "cancelled",
            "created_at": dt.datetime(2026, 11, 1, 10, 0), "cost": Decimal("500.00"), "currency": "USD",
        },
    ])
    metrics = pd.DataFrame([
        {"shipment_id": "SF-1", "delivered_at": dt.datetime(2026, 11, 1, 20, 0), "transit_hours": 10.0, "on_time": True},
        {"shipment_id": "SF-2", "delivered_at": None, "transit_hours": None, "on_time": None},
    ])
    rep = carrier_report(clean, metrics, carriers, lambda d, c: 1.0)
    assert list(rep.columns) == REPORT_COLUMNS
    assert list(rep["carrier_code"]) == ["BRQ", "SWF"]
    assert rep.iloc[0]["shipments"] == 0
    assert rep.iloc[0]["revenue_usd"] == 0.0
    assert rep.iloc[1]["shipments"] == 1
    assert rep.iloc[1]["delivered"] == 1
    assert rep.iloc[1]["on_time_rate"] == 1.0
    assert rep.iloc[1]["avg_transit_hours"] == 10.0
    assert rep.iloc[1]["revenue_usd"] == 100.0


# ---------------------------------------------------------------------------
# T9: load_shipments (mocked DB)
# ---------------------------------------------------------------------------


def test_load_shipments_runs_ddl_and_upsert():
    clean = pd.DataFrame([{
        "shipment_id": "SF-1",
        "customer_phone": None,
        "carrier_code": "SWF",
        "origin_city": "Tashkent",
        "dest_city": "Samarkand",
        "created_at": pd.Timestamp("2026-11-01 10:00:00"),
        "promised_date": dt.date(2026, 11, 3),
        "weight_kg": 1.25,
        "cost": Decimal("100.00"),
        "currency": "USD",
        "status": "created",
        "updated_at": pd.Timestamp("2026-11-01 12:00:00"),
    }])

    mock_cur = MagicMock()
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur

    with patch("shipfast.load.psycopg.connect", return_value=mock_conn) as mock_connect:
        load_shipments(clean, "postgresql://user:pass@localhost:5433/db")

    mock_connect.assert_called_once_with("postgresql://user:pass@localhost:5433/db")
    mock_cur.execute.assert_called_once_with(DDL)
    mock_cur.executemany.assert_called_once()
    sql, params = mock_cur.executemany.call_args[0]
    assert "ON CONFLICT (shipment_id) DO UPDATE" in sql
    assert "WHERE EXCLUDED.updated_at > shipfast.shipments.updated_at" in sql
    assert len(params) == 1
    assert params[0][0] == "SF-1" and params[0][1] is None


# ---------------------------------------------------------------------------
# T10: End-to-end CLI pipeline with mock API
# ---------------------------------------------------------------------------


def test_main_pipeline_end_to_end(tmp_path):
    data_dir = tmp_path / "data"
    events_dir = data_dir / "events"
    out_dir = tmp_path / "out"
    events_dir.mkdir(parents=True)

    (data_dir / "carriers.json").write_text(
        json.dumps({"carriers": [{"code": "SWF", "name": "Swift Cargo"}, {"code": "ORZ", "name": "Orzu"}]}),
        encoding="utf-8",
    )
    (data_dir / "cities.json").write_text(
        json.dumps({"Tashkent": ["toshkent"], "Samarkand": ["samarqand"]}),
        encoding="utf-8",
    )
    (data_dir / "shipments.csv").write_text(
        "shipment_id,customer_phone,carrier_code,origin_city,dest_city,created_at,promised_date,weight_kg,cost,currency,status,updated_at\n"
        "SF-1,90-123-45-67,swf,toshkent,Samarkand,2026-11-03 10:00,2026-11-05,1.5,100,USD,in_transit,2026-11-03 10:00:00\n"
        ",90-123-45-67,SWF,Tashkent,Samarkand,2026-11-03 10:00,2026-11-05,1.5,100,USD,created,2026-11-03 10:00:00\n",
        encoding="utf-8",
    )
    (events_dir / "2026-11-04.jsonl").write_text(
        '{"event_id": "E1", "shipment_id": "SF-1", "type": "delivered", "ts": "2026-11-04T05:00:00Z"}\n',
        encoding="utf-8",
    )

    customers_path = tmp_path / "customers.json"
    customers_path.write_text(json.dumps([{"id": i} for i in range(1, 5)]), encoding="utf-8")

    srv = make_server(port=0, key="test-key", customers_path=str(customers_path), flaky=False)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        rc = main([
            "--data", str(data_dir),
            "--out", str(out_dir),
            "--api-url", f"http://127.0.0.1:{port}",
            "--api-key", "test-key",
        ])
    finally:
        srv.shutdown()

    assert rc == 0
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary == {
        "rows_read": 2,
        "clean": 1,
        "rejected": 1,
        "rejects_by_reason": {"MISSING_ID": 1},
        "events": {"files": 1, "lines": 1, "bad_lines": 0, "duplicates": 0, "events": 1},
        "customers": 4,
    }
    clean_csv = (out_dir / "clean_shipments.csv").read_text(encoding="utf-8")
    assert "2026-11-03 10:00:00,2026-11-05,1.500,100.00,USD" in clean_csv
    metrics_csv = (out_dir / "delivery_metrics.csv").read_text(encoding="utf-8")
    assert "SF-1,2026-11-04 10:00:00,24.00,true" in metrics_csv
    report_csv = (out_dir / "carrier_report.csv").read_text(encoding="utf-8")
    assert "ORZ,Orzu,0,0,,,0.00" in report_csv
    assert "SWF,Swift Cargo,1,1,1.0000,24.00,100.00" in report_csv
