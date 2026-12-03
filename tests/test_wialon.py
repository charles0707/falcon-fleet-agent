import json
from datetime import datetime, timezone

import httpx

from falcon_fleet.wialon import WialonClient


def test_positions_en_un_appel_groupe():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        svc = httpx.QueryParams(request.content.decode())["svc"]
        params = json.loads(httpx.QueryParams(request.content.decode())["params"])
        calls.append((svc, params))
        if svc == "token/login":
            return httpx.Response(200, json={"eid": "sid-1"})
        assert svc == "core/batch" and "sid" in form
        return httpx.Response(200, json=[
            {"item": {"id": 11, "pos": {"y": 5.33, "x": -4.02, "s": 37, "c": 180, "t": 1764680000}}},
            {"error": 7},                       # unité non accessible avec ce jeton
            {"item": {"id": 13, "pos": None}},  # jamais positionnée
        ])

    client = WialonClient("jeton", http=httpx.Client(transport=httpx.MockTransport(handler)))
    got = client.positions([11, 12, 13])
    assert list(got) == [11]
    p = got[11]
    assert (p.lat, p.lon, p.speed_kmh, p.course) == (5.33, -4.02, 37.0, 180)
    assert p.at == datetime.fromtimestamp(1764680000, tz=timezone.utc)
    assert [c[0] for c in calls] == ["token/login", "core/batch"]
    assert [x["params"]["id"] for x in calls[1][1]["params"]] == [11, 12, 13]
    assert client.positions([]) == {}


def test_compteur_kilometrique_lu_et_recale():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        q = httpx.QueryParams(request.content.decode())
        svc, params = q["svc"], json.loads(q["params"])
        calls.append((svc, params))
        if svc == "token/login":
            return httpx.Response(200, json={"eid": "sid-1"})
        if svc == "core/search_item":
            return httpx.Response(200, json={"item": {"id": 11, "cnm": 23_100}})
        assert svc == "unit/update_mileage_counter"
        return httpx.Response(200, json={"cnm": params["newValue"]})

    client = WialonClient("jeton", http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.mileage_counter(11) == 23_100
    assert client.set_mileage_counter(11, 23_476.4) == 23_476
    assert calls[1][1] == {"id": 11, "flags": 0x2000}
    assert calls[2] == ("unit/update_mileage_counter", {"itemId": 11, "newValue": 23_476})
