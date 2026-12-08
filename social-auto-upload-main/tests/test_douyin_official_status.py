from flask import Flask

import pytest

import douyin_official


class _GatewayResponse:
    status_code = 502

    @staticmethod
    def json():
        raise ValueError("not json")


def test_non_json_upstream_5xx_is_reported_as_unavailable(monkeypatch):
    monkeypatch.setattr(
        douyin_official.requests,
        "request",
        lambda *args, **kwargs: _GatewayResponse(),
    )

    with pytest.raises(douyin_official.ServiceUnavailable):
        douyin_official._service("GET", "/v1/status")


def test_status_route_degrades_unavailable_service_to_safe_status(monkeypatch):
    def unavailable(*args, **kwargs):
        raise douyin_official.ServiceUnavailable("service offline")

    monkeypatch.setattr(douyin_official, "_service", unavailable)
    app = Flask(__name__)
    douyin_official.register(app)

    response = app.test_client().get("/api/v2/douyin/official/status")

    assert response.status_code == 200
    assert response.get_json()["data"] == {
        "available": False,
        "authorized": False,
        "connected": False,
        "message": "service offline",
    }
