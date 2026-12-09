from tokenmana import login
from tokenmana.config import secrets_load
from tokenmana.errors import ProviderError


def test_copilot_login_survives_a_network_error_while_polling(monkeypatch):
    replies = iter([
        {"device_code": "dc", "user_code": "AB-12", "verification_uri": "https://github.com/login/device"},
        ProviderError("Network error: [Errno 96] No message available on STREAM"),
        {"access_token": "tok"},
    ])

    def http_json(url, **kw):
        r = next(replies)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(login, "http_json", http_json)
    monkeypatch.setattr(login.time, "sleep", lambda s: None)
    monkeypatch.setattr(login, "copy_to_clipboard", lambda s: False)
    monkeypatch.setattr(login, "open_url", lambda u: None)
    monkeypatch.setattr(login, "copilot_user", lambda acc, token: {"login": "me", "copilot_plan": "business"})

    assert login.login_copilot({"id": "copilot", "type": "copilot"}, as_json=False) == 0
    assert secrets_load()["copilot"] == "tok"
