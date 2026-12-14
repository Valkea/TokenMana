import pytest

from tokenmana import login
from tokenmana.config import secrets_load
from tokenmana.errors import ApiError, ProviderError

DEVICE_CODE = {"device_code": "dc", "user_code": "AB-12", "verification_uri": "https://github.com/login/device"}
ME = {"login": "me", "copilot_plan": "business"}


def replay(replies):
    """Return a function that returns (or raises) each of `replies` in turn."""
    it = iter(replies)

    def call(*args, **kw):
        r = next(it)
        if isinstance(r, Exception):
            raise r
        return r
    return call


def fake_device_flow(monkeypatch, polls, users=(ME,)):
    """Replace the network, the clock's sleep and the browser for `login_copilot`.

    `polls` are the replies of the device-code request and of each token poll;
    `users` are the replies of each ``copilot_user`` call.
    """
    monkeypatch.setattr(login, "http_json", replay(polls))
    monkeypatch.setattr(login, "copilot_user", replay(users))
    monkeypatch.setattr(login.time, "sleep", lambda s: None)
    monkeypatch.setattr(login, "copy_to_clipboard", lambda s: False)
    monkeypatch.setattr(login, "open_url", lambda u: None)


def test_copilot_login_survives_a_network_error_while_polling(monkeypatch):
    fake_device_flow(monkeypatch, [
        DEVICE_CODE,
        ProviderError("Network error: [Errno 96] No message available on STREAM"),
        {"access_token": "tok"},
    ])

    assert login.login_copilot({"id": "copilot", "type": "copilot"}, as_json=False) == 0
    assert secrets_load()["copilot"] == "tok"


def test_copilot_login_survives_a_server_error_while_polling(monkeypatch):
    fake_device_flow(monkeypatch, [DEVICE_CODE, ApiError(502, "Bad Gateway"), {"access_token": "tok"}])

    assert login.login_copilot({"id": "copilot", "type": "copilot"}, as_json=False) == 0
    assert secrets_load()["copilot"] == "tok"


def test_copilot_login_stops_on_a_client_error_while_polling(monkeypatch):
    fake_device_flow(monkeypatch, [DEVICE_CODE, ApiError(404, "Not Found")])

    with pytest.raises(ApiError):
        login.login_copilot({"id": "copilot", "type": "copilot"}, as_json=False)


def test_copilot_login_reports_the_network_error_when_the_code_expires(monkeypatch, capsys):
    clock = iter(range(0, 10_000, 10))

    def http_json(url, **kw):
        if url.endswith("/login/device/code"):
            return {**DEVICE_CODE, "expires_in": 30}
        raise ProviderError("Network error: timed out")

    fake_device_flow(monkeypatch, [])
    monkeypatch.setattr(login, "http_json", http_json)
    monkeypatch.setattr(login.time, "time", lambda: next(clock))

    assert login.login_copilot({"id": "copilot", "type": "copilot"}, as_json=False) == 1
    assert "Network error: timed out" in capsys.readouterr().out


def test_copilot_login_checks_the_plan_again_after_a_network_error(monkeypatch, capsys):
    fake_device_flow(monkeypatch, [DEVICE_CODE, {"access_token": "tok"}],
                     users=[ProviderError("Network error: timed out"), ME])

    assert login.login_copilot({"id": "copilot", "type": "copilot"}, as_json=False) == 0
    assert secrets_load()["copilot"] == "tok"
    assert "Signed in as me (business)" in capsys.readouterr().out


def test_copilot_login_keeps_the_token_when_the_plan_check_keeps_failing(monkeypatch, capsys):
    fake_device_flow(monkeypatch, [DEVICE_CODE, {"access_token": "tok"}],
                     users=[ProviderError("Network error: timed out"), ApiError(503, "Unavailable"),
                            ProviderError("Network error: timed out")])

    assert login.login_copilot({"id": "copilot", "type": "copilot"}, as_json=False) == 0
    assert secrets_load()["copilot"] == "tok"
    assert "could not check the Copilot plan yet (Network error: timed out)" in capsys.readouterr().out


def test_copilot_login_drops_the_token_when_copilot_refuses_the_account(monkeypatch, capsys):
    fake_device_flow(monkeypatch, [DEVICE_CODE, {"access_token": "tok"}], users=[ApiError(403, "Forbidden")])

    assert login.login_copilot({"id": "copilot", "type": "copilot"}, as_json=False) == 1
    assert "copilot" not in secrets_load()
    assert "Copilot API refused this account (403)" in capsys.readouterr().out
