"""Tests du format des points (identique à l'export InfluxDB de MyElectricalData v1)"""

import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from med_influx import points as pts
from med_influx.influx import InfluxDB
from med_influx.main import load_options, resolve_prices
from med_influx.tariff import interval_minutes, parse_offpeak_ranges

PDL = "12345678901234"
UTC_TZ = ZoneInfo("UTC")
PARIS = ZoneInfo("Europe/Paris")


def row(day: date, value: int, interval_start: str | None = None, raw_data=None) -> SimpleNamespace:
    return SimpleNamespace(date=day, value=value, interval_start=interval_start, raw_data=raw_data)


def test_force_round_truncates_like_v1() -> None:
    assert pts.force_round(1.234567, 5) == 1.23456
    assert pts.force_round(0.0000099, 5) == 0.0


def test_line_protocol_types_and_escaping() -> None:
    ts = datetime(2024, 1, 15, tzinfo=UTC)
    line = pts.to_line_protocol(
        "ecowatt_daily", {"usage_point_id": PDL, "note": "a b,c=d"}, {"value": 2, "message": 'x "y"', "n": None}, ts
    )
    assert line == f'ecowatt_daily,note=a\\ b\\,c\\=d,usage_point_id={PDL} value=2i,message="x \\"y\\"" {int(ts.timestamp())}'
    assert pts.to_line_protocol("x", {}, {"only": None}, ts) is None


def test_localize_prefers_standard_time_like_pytz() -> None:
    assert pts.localize(datetime(2024, 10, 27, 2, 30), PARIS).utcoffset() == timedelta(hours=1)
    assert pts.localize(datetime(2024, 7, 1, 12), PARIS).utcoffset() == timedelta(hours=2)


def test_daily_points() -> None:
    (ts, line), = pts.daily_points(PDL, "consumption", [row(date(2024, 3, 5), 12345)], 0.2, UTC_TZ)
    assert ts == datetime(2024, 3, 5, tzinfo=UTC_TZ)
    assert line == f"consumption,month=03,usage_point_id={PDL},year=2024 Wh=12345.0,kWh=12.345,price=2.469 {int(ts.timestamp())}"


def test_detail_points_hp_hc_and_prices() -> None:
    prices = pts.Prices(base=0.2, hc=0.1, hp=0.3, production=0.05)
    rows = [row(date(2024, 3, 5), 1000, "23:00", {"p": "PT30M"}), row(date(2024, 3, 5), 2000, "12:30")]
    (ts_hc, hc), (_, hp) = pts.detail_points(PDL, "consumption", rows, prices, [(22 * 60, 6 * 60)], PARIS)
    assert ts_hc == datetime(2024, 3, 5, 23, tzinfo=PARIS)
    assert hc.startswith(
        f"consumption_detail,internal=30,measure_type=HC,month=03,usage_point_id={PDL},year=2024 "
        "W=1000.0,kW=1.0,Wh=500.0,kWh=0.5,price=0.05 "
    )
    assert "measure_type=HP" in hp and "price=0.3 " in hp


def test_detail_production_and_weekend_offpeak() -> None:
    prices = pts.Prices(production=0.1)
    (_, line), = pts.detail_points(PDL, "production", [row(date(2024, 6, 1), 3000, "13:00")], prices, [], UTC_TZ, True)
    # 1er juin 2024 = samedi, option HC_NUIT_WEEKEND : tout le samedi en HC
    assert line.startswith("production_detail,internal=30,measure_type=HC,") and "Wh=1500.0,kWh=1.5,price=0.15 " in line


def test_tempo_and_ecowatt_points() -> None:
    (_, tempo), = pts.tempo_points(PDL, [SimpleNamespace(id="2024-01-15", color="RED")], UTC_TZ)
    assert tempo.startswith(f'tempo,usage_point_id={PDL} color="RED" ')
    signal = SimpleNamespace(periode=datetime(2024, 1, 15), dvalue=2, message="Tendu", values=[1] * 23 + [3])
    points = pts.ecowatt_points(PDL, [signal], UTC_TZ)
    assert len(points) == 25
    assert points[0][1].startswith(f'ecowatt_daily,usage_point_id={PDL} value=2i,message="Tendu" ')
    assert points[-1][1].startswith(f"ecowatt_detail,usage_point_id={PDL} value=3i ")


def test_tariff_helpers() -> None:
    assert parse_offpeak_ranges("HC (22H00-6H00)") == [(1320, 360)]
    assert parse_offpeak_ranges(["01:30-07:30", "12:00-14:00"]) == [(90, 450), (720, 840)]
    assert interval_minutes({"p": "PT15M"}) == 15 and interval_minutes(None) == 30


def test_resolve_prices_options_then_offer() -> None:
    opts = SimpleNamespace(consumption_price_base=None, consumption_price_hc=0.12, consumption_price_hp=None, production_price=None)
    offer = SimpleNamespace(base_price=0.2, hc_price=None, hp_price=0.25)
    prices = resolve_prices(opts, offer)
    assert (prices.base, prices.hc, prices.hp, prices.production) == (0.2, 0.12, 0.25, 0.0)


def test_load_options_requires_connection_settings(tmp_path) -> None:
    path = tmp_path / "options.json"
    path.write_text(json.dumps({"influxdb_hostname": "influxdb"}))
    with pytest.raises(ValueError, match="influxdb_org"):
        load_options(str(path))
    path.write_text(json.dumps({
        "influxdb_hostname": "influxdb", "influxdb_org": "o", "influxdb_bucket": "b", "influxdb_token": "t",
        "postgres_password": "p",
    }))
    opts = load_options(str(path))
    assert opts.influxdb_port == 8086 and opts.timezone == "UTC" and opts.consumption_price_base is None


class FakeInflux:
    def __init__(self, count: int = 0, retention: int = 0) -> None:
        self.count, self.retention, self.writes = count, retention, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Token secret"
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "pass"})
        if request.url.path == "/api/v2/buckets":
            rules = [{"everySeconds": self.retention}] if self.retention else []
            return httpx.Response(200, json={"buckets": [{"name": "b", "retentionRules": rules}]})
        if request.url.path == "/api/v2/query":
            return httpx.Response(200, text=f",result,table,_value\n,_result,0,{self.count}\n")
        self.writes.append(request.content.decode())
        return httpx.Response(204)


def make_influx(fake: FakeInflux) -> InfluxDB:
    influx = InfluxDB("http", "influxdb", 8086, "o", "b", "secret")
    influx.client = httpx.Client(
        base_url=influx.url, transport=httpx.MockTransport(fake.handler), headers={"Authorization": "Token secret"}
    )
    return influx


def test_sync_skips_when_counts_match() -> None:
    fake = FakeInflux(count=2)
    influx = make_influx(fake)
    influx.check()
    points = pts.daily_points(PDL, "consumption", [row(date(2024, 3, d), 1000) for d in (1, 2)], 0.2, UTC_TZ)
    assert influx.sync("consumption", PDL, points) == 0 and fake.writes == []
    fake.count = 1
    assert influx.sync("consumption", PDL, points) == 2 and len(fake.writes) == 1


def test_points_beyond_retention_are_not_sent() -> None:
    fake = FakeInflux(retention=30 * 86400)
    influx = make_influx(fake)
    influx.check()
    today = datetime.now(UTC).date()
    points = pts.daily_points(
        PDL, "consumption", [row(today - timedelta(days=400), 1), row(today - timedelta(days=1), 1)], 0.2, UTC_TZ
    )
    assert influx.sync("consumption", PDL, points) == 1


def test_write_retries_then_splits_batches_on_timeout(monkeypatch) -> None:
    monkeypatch.setattr("med_influx.influx.time.sleep", lambda _: None)
    accepted: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        lines = request.content.decode().count("\n") + 1
        if lines > 100:  # InfluxDB trop lent pour les gros lots
            return httpx.Response(500, json={"code": "internal error", "message": "timeout"})
        accepted.append(lines)
        return httpx.Response(204)

    influx = InfluxDB("http", "influxdb", 8086, "o", "b", "secret", batch_size=500)
    influx.client = httpx.Client(base_url=influx.url, transport=httpx.MockTransport(handler))
    assert influx.write([f"m v={i}i {i}" for i in range(700)]) == 700
    assert sum(accepted) == 700 and max(accepted) <= 100


def test_write_client_error_is_not_retried() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"message": "unable to parse"})

    influx = InfluxDB("http", "influxdb", 8086, "o", "b", "secret")
    influx.client = httpx.Client(base_url=influx.url, transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match="HTTP 400"):
        influx.write(["bad"])
    assert len(calls) == 1


# --- Mode incrémental ---

from med_influx.main import export_once, since_day  # noqa: E402
from med_influx.source import UsagePoint  # noqa: E402
from med_influx.state import State  # noqa: E402


class FakeSource:
    def __init__(self, days: list[date]) -> None:
        self.days = days
        self.calls: list[tuple] = []

    def usage_points(self):
        return [UsagePoint(usage_point_id=PDL, offpeak_hours=["22:00-06:00"])]

    def offer_prices(self, offer_id):
        return None

    def tempo_days(self):
        return []

    def ecowatt(self):
        return []

    def readings(self, direction, pdl, detailed, since=None):
        self.calls.append((direction, detailed, since))
        days = [d for d in self.days if since is None or d >= since]
        if detailed:
            return [row(d, 1000, "12:00") for d in days]
        return [row(d, 1000) for d in days]


def make_opts(tmp_path, **overrides):
    path = tmp_path / "options.json"
    path.write_text(json.dumps({
        "influxdb_hostname": "influxdb", "influxdb_org": "o", "influxdb_bucket": "b", "influxdb_token": "t",
        "postgres_password": "p", "start_date": "", "export_tempo": False, "export_ecowatt": False, "export_production": False,
        **overrides,
    }))
    return load_options(str(path))


def test_incremental_export_reads_only_since_last_day_minus_margin(tmp_path) -> None:
    opts = make_opts(tmp_path)
    assert opts.full_export is False and opts.margin_days == 3
    state = State(str(tmp_path / "state.json"))
    influx = make_influx(FakeInflux())
    days = [date(2026, 11, d) for d in range(1, 29)]
    source = FakeSource(days)

    export_once(opts, source, influx, state)  # sans mémoire : tout l'historique
    assert [c[2] for c in source.calls] == [None, None]
    assert State(str(tmp_path / "state.json")).last_day(PDL, "consumption_detail") == date(2026, 11, 28)

    source.calls.clear()
    source.days.append(date(2026, 11, 29))
    export_once(opts, source, influx, State(str(tmp_path / "state.json")))
    assert [c[2] for c in source.calls] == [date(2026, 11, 25), date(2026, 11, 25)]
    assert State(str(tmp_path / "state.json")).last_day(PDL, "consumption") == date(2026, 11, 29)


def test_full_export_option_always_reads_everything(tmp_path) -> None:
    opts = make_opts(tmp_path, full_export=True)
    state = State(str(tmp_path / "state.json"))
    state.set_last_day(PDL, "consumption", date(2026, 11, 28))
    assert since_day(opts, state, PDL, "consumption") is None


def test_state_not_updated_when_write_fails(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("med_influx.influx.time.sleep", lambda _: None)
    opts = make_opts(tmp_path, export_detail=False)
    state = State(str(tmp_path / "state.json"))
    influx = InfluxDB("http", "influxdb", 8086, "o", "b", "secret")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "pass"})
        if request.url.path == "/api/v2/buckets":
            return httpx.Response(200, json={"buckets": [{"name": "b"}]})
        if request.url.path == "/api/v2/query":
            return httpx.Response(200, text=",result,table,_value\n,_result,0,0\n")
        return httpx.Response(400, json={"message": "refusé"})

    influx.client = httpx.Client(base_url=influx.url, transport=httpx.MockTransport(handler))
    results = export_once(opts, FakeSource([date(2026, 11, 1)]), influx, state)
    assert results["errors"] and state.last_day(PDL, "consumption") is None


def test_log_shows_mode_and_counts(tmp_path, caplog) -> None:
    caplog.set_level("INFO")
    opts = make_opts(tmp_path, export_detail=False)
    fake = FakeInflux()
    influx = make_influx(fake)
    source = FakeSource([date(2026, 11, d) for d in range(1, 29)])

    results = export_once(opts, source, influx, State(str(tmp_path / "state.json")))
    assert "mode total (premier passage, aucun jour mémorisé)" in caplog.text
    assert results["read"] == 28 and results["sent"] == 28

    caplog.clear()
    results = export_once(opts, source, influx, State(str(tmp_path / "state.json")))
    assert "mode incrémental depuis le 2026-11-25" in caplog.text
    assert "4 relevés dans MyElectricalData, du 2026-11-25 au 2026-11-28" in caplog.text
    assert results["read"] == 4


def test_usage_point_settings_reproduce_v1_config(tmp_path) -> None:
    """Prix et heures creuses par PDL et par jour, comme offpeak_hours_0..6 et les prix de la config v1"""
    from med_influx.main import pdl_options, resolve_offpeak, resolve_prices

    opts = make_opts(tmp_path, consumption_price_base=0.2, usage_points=[{
        "usage_point_id": PDL, "consumption_price_hc": 0.15, "consumption_price_hp": 0.21,
        **{f"offpeak_hours_{i}": "1H00-7H00;15H00-17H00" for i in range(5)},
        "offpeak_hours_5": "22H00-6H00;12H00-14H00", "offpeak_hours_6": "",
    }])
    pdl_opts = pdl_options(opts, PDL)
    prices = resolve_prices(opts, SimpleNamespace(base_price=1, hc_price=1, hp_price=1), pdl_opts)
    assert (prices.base, prices.hc, prices.hp) == (0.2, 0.15, 0.21)
    ranges, _ = resolve_offpeak(opts, UsagePoint(usage_point_id=PDL, offpeak_hours=["22:00-06:00"]), pdl_opts)
    monday, saturday, sunday = date(2026, 9, 7), date(2026, 9, 12), date(2026, 9, 13)
    rows = [row(monday, 1000, "06:30"), row(monday, 1000, "07:00"), row(monday, 1000, "16:30"),
            row(saturday, 1000, "12:00"), row(sunday, 1000, "01:00")]
    lines = [line for _, line in pts.detail_points(PDL, "consumption", rows, prices, ranges, ZoneInfo("UTC"))]
    assert [("measure_type=HC" in line) for line in lines] == [True, False, True, True, False]


def test_start_date_leaves_older_history_untouched(tmp_path) -> None:
    opts = make_opts(tmp_path, start_date="2026-11-10", full_export=True)
    state = State(str(tmp_path / "state.json"))
    assert since_day(opts, state, PDL, "consumption") == date(2026, 11, 10)
    state.set_last_day(PDL, "consumption", date(2026, 11, 28))
    opts.full_export = False
    assert since_day(opts, state, PDL, "consumption") == date(2026, 11, 25)
    with pytest.raises(ValueError):
        make_opts(tmp_path, start_date="10/11/2026")


def test_start_date_defaults_to_end_of_v1_export(tmp_path) -> None:
    path = tmp_path / "defaults.json"
    path.write_text(json.dumps({"influxdb_hostname": "h", "influxdb_org": "o", "influxdb_bucket": "b",
                                "influxdb_token": "t", "postgres_password": "p"}))
    opts = load_options(str(path))
    assert since_day(opts, State(str(tmp_path / "state.json")), PDL, "consumption") == date(2026, 11, 26)
