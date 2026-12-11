from datetime import date

import httpx

from med_influx import source as src
from med_influx.source import Source, parse_reading


def test_parse_reading_formats():
    r = parse_reading({"v": "1234", "d": "2026-12-01"}, False)
    assert (r.date, r.interval_start, r.value) == (date(2026, 12, 1), None, 1234)
    r = parse_reading({"v": "500", "d": "2026-12-01 00:30:00", "p": "PT30M"}, True)
    assert (r.date, r.interval_start, r.value, r.raw_data["p"]) == (date(2026, 12, 1), "00:30", 500, "PT30M")
    r = parse_reading({"v": 42.0, "d": "2026-12-01T23:30:00+01:00"}, True)
    assert (r.date, r.interval_start, r.value) == (date(2026, 12, 1), "23:30", 42)
    assert parse_reading({"v": None, "d": "2026-12-01"}, False) is None


def make_source(handler):
    s = Source("http://med:8100/api")
    s.client = httpx.Client(base_url=s.api_url, transport=httpx.MockTransport(handler))
    return s


def test_readings_use_sync_range_and_chunks():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/sync/status":
            return httpx.Response(200, json={"pdls": [{"usage_point_id": "P", "sync_types": {
                "consumption_detailed": {"oldest_data_date": "2026-10-01", "newest_data_date": "2026-12-09"}}}]})
        q = dict(request.url.params)
        calls.append((path, q["start"], q["end"]))
        pts = [{"v": "100", "d": f"{q['start']} 00:00:00", "p": "PT30M"},
               {"v": "200", "d": f"{q['start']} 00:30:00", "p": "PT30M"}]
        return httpx.Response(200, json={"success": True, "data": {"grandeur": [{"points": pts}]}})

    s = make_source(handler)
    rows = s.readings("consumption", "P", True)
    assert calls[0] == ("/api/enedis/consumption/detail/batch/P", "2026-10-01", "2026-11-01")
    assert calls[-1][2] == "2026-12-10"
    assert all(c[0].endswith("/batch/P") for c in calls)
    assert rows[0].date == date(2026, 10, 1) and rows[0].interval_start == "00:00"
    assert rows == sorted(rows, key=lambda r: (r.date, r.interval_start))
    # since après le dernier jour synchronisé : aucune requête
    calls.clear()
    assert s.readings("consumption", "P", True, since=date(2026, 12, 10)) == []
    assert calls == []


def test_daily_without_sync_status_and_offers():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/sync/status":
            return httpx.Response(500)
        if path == "/api/energy/offers":
            return httpx.Response(200, json={"success": True, "data": [
                {"id": "a", "base_price": 0.2, "hc_price": None, "hp_price": None}]})
        if path == "/api/ecowatt/history":
            q = dict(request.url.params)
            assert (date.fromisoformat(q["end_date"]) - date.fromisoformat(q["start_date"])).days <= 365
            return httpx.Response(200, json=[{"periode": q["start_date"] + "T00:00:00", "dvalue": 1,
                                              "message": "", "values": [1] * 24}])
        if path == "/api/tempo":
            return httpx.Response(200, json={"success": True, "data": [{"date": "2026-12-01", "color": "BLUE"}]})
        return httpx.Response(200, json={"success": True, "data": {"grandeur": [{"points": [
            {"v": "10", "d": "2026-12-01"}]}]}})

    s = make_source(handler)
    assert [r.value for r in s.readings("production", "P", False, since=date(2026, 11, 26))] == [10]
    assert s.offer_prices("a").base_price == 0.2 and s.offer_prices("b") is None
    assert s.tempo_days()[0].color == "BLUE"
    eco = s.ecowatt()
    assert eco[0].periode == src.ECOWATT_FIRST_DAY and len(eco[0].values) == 24


def test_open_source_falls_back_to_internal_host(monkeypatch):
    from med_influx import main

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "11.0.0.1":
            raise httpx.ConnectError("Connection refused")
        return httpx.Response(200, json={"success": True, "data": []})

    real_client = httpx.Client
    monkeypatch.setattr(src.httpx, "Client",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    s = main.open_source(["http://11.0.0.1:8100/api", "http://abc-enedisgateway2mqtt:8100/api"])
    with s as source:
        assert source.api_url == "http://abc-enedisgateway2mqtt:8100/api"
        assert source.client is not None
    assert source.client is None


def test_discover_uses_supervisor_info(monkeypatch):
    seen = []

    def fake_get(url, **kw):
        seen.append(url)
        req = httpx.Request("GET", url)
        if url.endswith("/supervisor/info"):
            return httpx.Response(200, request=req, json={"data": {"addons": [
                {"slug": "a1_enedisgateway2mqtt", "state": "stopped"},
                {"slug": "db21ed7f_enedisgateway2mqtt", "state": "started"},
                {"slug": "core_mosquitto", "state": "started"}]}})
        return httpx.Response(403, request=req)

    monkeypatch.setenv("SUPERVISOR_TOKEN", "t")
    monkeypatch.setattr(src.httpx, "get", fake_get)
    assert src.discover_med_hostname() == "db21ed7f-enedisgateway2mqtt"
    assert seen == ["http://supervisor/supervisor/info"]
