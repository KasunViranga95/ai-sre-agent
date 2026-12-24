"""Public, read-only website. It has no route, socket or key that could change anything."""
from __future__ import annotations

import hmac
import json
import os
import pathlib

from fastapi import Depends

from .web import make_app

SNAPSHOT = pathlib.Path(os.environ.get("SNAPSHOT", "/public/snapshot.json"))
# Public on purpose: these open a read-only page and are printed in the README.
DEMO_ACCOUNTS = {"demo": "demo-readonly", "recruiter": "recruiter-readonly"}


def verify(username, password):
    expected = DEMO_ACCOUNTS.get(username)
    return expected is not None and hmac.compare_digest(expected.encode(), password.encode())


app, session = make_app(operator=False, hosts=os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(","),
                        verify=verify, secure_cookie=os.environ.get("INSECURE_COOKIE") != "1",
                        demo_accounts=[{"username": u, "password": p} for u, p in DEMO_ACCOUNTS.items()])


def status(_: str = Depends(session)):
    try:
        return json.loads(SNAPSHOT.read_text())
    except (OSError, ValueError):
        return {"time": 0, "status": None, "found": [], "incidents": [], "activity": [], "trends": {}}


app.get("/api/status")(status)
app.router.routes.insert(0, app.router.routes.pop())      # before the static files, which match every path
