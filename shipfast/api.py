"""T7: client for the ShipFast partner API (mock_api/server.py)."""
from __future__ import annotations

import datetime as dt
import time

import requests  # noqa: F401


class ApiError(Exception):
    """Raised for API failures. `status` is the HTTP status code, or None for a timeout/connection error."""

    def __init__(self, status, message=""):
        super().__init__(f"API error {status}: {message}")
        self.status = status


class ApiClient:
    def __init__(self, base_url, api_key, timeout=2.0, max_retries=4, backoff=0.5, sleep=time.sleep):
        """Keep every argument. Always wait with self.sleep (never time.sleep directly): tests replace it."""
        self.base_url = str(base_url).rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff = backoff
        self.sleep = sleep
        self._rates_cache: dict[dt.date, dict] = {}
        self._exact_rates_cache: dict[dt.date, dict | None] = {}

    def get_json(self, path, params=None):
        """GET base_url + path with retries. Returns the parsed JSON body."""
        url = f"{self.base_url}/{str(path).lstrip('/')}"
        headers = {"X-API-Key": self.api_key}
        retry_statuses = {429, 500, 502, 503, 504}
        last_status = None
        last_message = ""

        for attempt in range(self.max_retries + 1):
            try:
                resp = requests.get(url, params=params, headers=headers, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_status = None
                last_message = str(exc)
                if attempt == self.max_retries:
                    break
                self.sleep(self.backoff * (2 ** attempt))
                continue

            if resp.status_code == 200:
                return resp.json()

            if resp.status_code in retry_statuses:
                last_status = resp.status_code
                last_message = resp.text
                if attempt == self.max_retries:
                    break
                delay = self.backoff * (2 ** attempt)
                retry_after = resp.headers.get("Retry-After")
                if retry_after is not None:
                    try:
                        delay = float(retry_after)
                    except ValueError:
                        pass
                self.sleep(delay)
                continue

            raise ApiError(resp.status_code, resp.text)

        raise ApiError(last_status, last_message)

    def get_rates(self, day: dt.date) -> dict:
        """Rates for `day` (or the closest earlier day that has rates, at most 7 days back). Cached."""
        if isinstance(day, dt.datetime):
            day = day.date()
        if day in self._rates_cache:
            return self._rates_cache[day]

        last_err: ApiError | None = None
        for back in range(8):
            candidate = day - dt.timedelta(days=back)
            if candidate in self._exact_rates_cache:
                cached = self._exact_rates_cache[candidate]
                if cached is None:
                    last_err = ApiError(404, "cached 404")
                    continue
                self._rates_cache[day] = cached
                return cached
            try:
                payload = self.get_json("/rates", params={"date": candidate.isoformat()})
            except ApiError as exc:
                if exc.status == 404:
                    self._exact_rates_cache[candidate] = None
                    last_err = exc
                    continue
                raise
            rates = payload["rates"]
            self._exact_rates_cache[candidate] = rates
            self._rates_cache[day] = rates
            return rates

        assert last_err is not None
        raise last_err

    def get_rate(self, day: dt.date, currency: str) -> float:
        """Units of `currency` per 1 USD on `day`. USD is always 1.0 (no request)."""
        cur = str(currency).strip().upper()
        if cur == "USD":
            return 1.0
        rates = self.get_rates(day)
        if cur not in rates:
            raise ValueError(f"Unknown currency {cur!r} for {day}")
        return float(rates[cur])

    def get_all_customers(self) -> list:
        """Every customer, following next_page until it is null."""
        customers: list = []
        page = 1
        while True:
            payload = self.get_json("/customers", params={"page": page})
            customers.extend(payload.get("items", []))
            next_page = payload.get("next_page")
            if next_page is None:
                break
            page = next_page
        return customers
