"""Sign-in flows: the GitHub device flow for Copilot, and vendor CLI logins."""
from __future__ import annotations

import json
import re
import subprocess
import time

from .config import secrets_save
from .errors import ApiError, ProviderError
from .net import http_json
from .providers.copilot import COPILOT_CLIENT_ID, copilot_host, copilot_user
from .util import copy_to_clipboard, open_url


def emit(event, as_json, **kw):
    """Report a login event, as a JSON line or as text.

    Parameters
    ----------
    event : str
        ``"code"``, ``"url"``, ``"log"``, ``"info"``, ``"done"`` or ``"error"``.
    as_json : bool
        Print one JSON object per line (for the UIs) instead of text.
    **kw
        Event fields, e.g. ``message``, ``line``, ``user_code``,
        ``verification_uri``.
    """
    if as_json:
        print(json.dumps(dict(event=event, **kw)), flush=True)
    elif event == "code":
        print(f"\n  Open {kw['verification_uri']} and enter code:  {kw['user_code']}"
              + ("  (copied to clipboard)" if kw.get("copied") else "") + "\n", flush=True)
    elif event in ("done", "error", "log", "info"):
        print(kw.get("message") or kw.get("line") or "", flush=True)


def transient(e):
    """Tell whether a request error may go away if the request is sent again.

    Parameters
    ----------
    e : ApiError or ProviderError

    Returns
    -------
    bool
        True for a network error, a timeout or an HTTP 5xx status.
    """
    return isinstance(e, ProviderError) or e.status >= 500


def login_copilot(acc, as_json):
    """Sign a Copilot account in with the GitHub device flow.

    Shows (and copies) the user code, opens the verification page, polls for
    the token, checks that the account has Copilot, then stores the token in
    ``secrets.json``. A poll that fails with a network error or an HTTP 5xx
    status is sent again until the code expires. When the Copilot check keeps
    failing that way, the token is stored without the check.

    Parameters
    ----------
    acc : dict
        Account config of type ``"copilot"``.
    as_json : bool
        Emit JSON events.

    Returns
    -------
    int
        Exit code: 0 when signed in.

    Raises
    ------
    ApiError, ProviderError
        When the device-code request fails, or a poll gets an HTTP 4xx status.
    """
    host = copilot_host(acc)
    d = http_json(f"https://{host}/login/device/code", data={"client_id": COPILOT_CLIENT_ID, "scope": "read:user"},
                  form=True)
    copied = copy_to_clipboard(d["user_code"])
    emit("code", as_json, user_code=d["user_code"], verification_uri=d["verification_uri"],
         expires_in=d.get("expires_in"), copied=copied)
    open_url(d["verification_uri"])
    interval = int(d.get("interval") or 5)
    deadline = time.time() + int(d.get("expires_in") or 900)
    net_error = None
    while time.time() < deadline:
        time.sleep(interval)
        try:
            r = http_json(f"https://{host}/login/oauth/access_token", form=True, data={
                "client_id": COPILOT_CLIENT_ID, "device_code": d["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
        except (ApiError, ProviderError) as e:  # a network or server error on one poll: poll again
            if not transient(e):
                raise
            net_error = e
            continue
        net_error = None
        if r.get("access_token"):
            return finish_copilot_login(acc, r["access_token"], interval, as_json)
        err = r.get("error")
        if err == "slow_down":
            interval += 5
        elif err != "authorization_pending":
            emit("error", as_json, message=r.get("error_description") or err or "login failed")
            return 1
    emit("error", as_json, message="Code expired, try again" + (f" ({net_error})" if net_error else ""))
    return 1


def finish_copilot_login(acc, token, interval, as_json, attempts=3):
    """Check that a new Copilot token has a Copilot seat, then store it.

    Parameters
    ----------
    acc : dict
        Account config of type ``"copilot"``.
    token : str
        GitHub OAuth token from the device flow.
    interval : int
        Seconds to wait before checking again after a network or server error.
    as_json : bool
        Emit JSON events.
    attempts : int, default 3
        Checks to make before storing the token without the check.

    Returns
    -------
    int
        Exit code: 0 when the token is stored.
    """
    for attempt in range(attempts):
        if attempt:
            time.sleep(interval)
        try:
            who = copilot_user(acc, token)
            break
        except (ApiError, ProviderError) as e:
            if not transient(e):
                emit("error", as_json, message=f"Signed in, but Copilot API refused this account ({e.status}). "
                                               "Is a Copilot seat assigned to it?")
                return 1
            err = e
    else:
        # GitHub gave the token, so keep it: the next refresh shows whether the account has Copilot.
        secrets_save(acc["id"], token)
        emit("done", as_json, message=f"Signed in, but could not check the Copilot plan yet ({err})")
        return 0
    secrets_save(acc["id"], token)
    emit("done", as_json, message=f"Signed in as {who.get('login')} ({who.get('copilot_plan', '?')})",
         identity=who.get("login"))
    return 0


def login_cli(acc, argv, env, as_json):
    """Run a vendor CLI login and stream its output.

    The CLI opens the browser itself; in JSON mode, URLs found in its output
    are also emitted as ``url`` events.

    Parameters
    ----------
    acc : dict
        Account config (unused).
    argv : list of str
        Login command line.
    env : dict of str to str
        Environment for the command.
    as_json : bool
        Emit JSON events.

    Returns
    -------
    int
        The command's exit code.
    """
    proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            stdin=subprocess.DEVNULL if as_json else None)
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            emit("log", as_json, line=line)
            m = re.search(r"https://\S+", line)
            if m and as_json:
                emit("url", as_json, url=m.group(0))
    rc = proc.wait()
    emit("done" if rc == 0 else "error", as_json, message="Signed in" if rc == 0 else f"login exited with {rc}")
    return rc
