"""What the private console and the public viewer share: sign-in, headers, static files and the sandbox."""
from __future__ import annotations

import hashlib
import hmac
import pathlib
import secrets
import time
from collections import OrderedDict, deque

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import pdf, policy, sandbox

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
COOKIE = "sre_session"
SESSION_SECONDS = 8 * 3600
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def check_password(password: str, stored: str) -> bool:
    salt, digest = stored.split(":")
    return hmac.compare_digest(hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex(), digest)


class RateLimit:
    """Counts per address, never per account, so nobody can lock the shared demo account for others."""

    def __init__(self, limit, seconds, keep=5000):
        self.limit, self.seconds, self.keep, self.hits = limit, seconds, keep, OrderedDict()

    def ok(self, who) -> bool:
        now = time.monotonic()
        q = self.hits.setdefault(who, deque())
        self.hits.move_to_end(who)
        while len(self.hits) > self.keep:
            self.hits.popitem(last=False)
        while q and q[0] < now - self.seconds:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True


def pdf_response(report: dict) -> Response:
    name = f"{report['tickets']['incident']}-RCA.pdf"
    return Response(pdf.build(report), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


class Login(BaseModel):
    username: str = Field(max_length=60)
    password: str = Field(max_length=200)


class SandboxCheck(BaseModel):
    scenario: str = Field(max_length=40)
    action: str = Field(max_length=200)
    params: dict[str, str | int] = Field(default_factory=dict, max_length=4)


def make_app(*, operator: bool, hosts: list[str], verify, secure_cookie: bool, demo_accounts=()) -> tuple[FastAPI, object]:
    """verify(username, password) -> bool. Returns the app and the dependency that requires a session."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    key = secrets.token_bytes(32)              # new at each start: a restart signs everyone out
    logins, calls = RateLimit(10, 300), RateLimit(240, 60)

    def sign(text):
        return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()

    def address(request: Request):
        # Only the public viewer sits behind Caddy, which replaces this header with the real address.
        forwarded = None if operator else request.headers.get("x-real-ip")
        return forwarded or (request.client.host if request.client else "?")

    def session(request: Request) -> str:
        user, _, rest = request.cookies.get(COOKIE, "").partition("|")
        expires, _, mac = rest.partition("|")
        if not hmac.compare_digest(mac.encode(), sign(f"{user}|{expires}").encode()) or float(expires) < time.time():
            raise HTTPException(401, "Please sign in.")
        return user

    app.state.limits = (logins, calls)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            if not calls.ok(address(request)):
                return Response(status_code=429)
            # A page on another site cannot add this header without permission, which is never given.
            if request.method != "GET" and request.headers.get("x-requested-with") != "sre-agent":
                return Response(status_code=403)
        response = await call_next(request)
        response.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Cache-Control": "no-store"})
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/api/start")
    def start(request: Request):
        try:
            user = session(request)
        except HTTPException:
            user = None
        return {"user": user, "operator": operator, "demo_accounts": list(demo_accounts)}

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response):
        if not logins.ok(address(request)):
            raise HTTPException(429, "Too many tries. Wait 5 minutes.")
        if not verify(body.username, body.password):
            raise HTTPException(401, "Wrong name or password.")
        text = f"{body.username}|{int(time.time()) + SESSION_SECONDS}"
        response.set_cookie(COOKIE, f"{text}|{sign(text)}", max_age=SESSION_SECONDS, httponly=True,
                            samesite="strict", secure=secure_cookie)
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/policy")
    def show_policy(_: str = Depends(session)):
        return {"actions": [{"name": a.name, "title": a.title, "effect": a.effect, "outage": a.causes_outage,
                             "params": {k: list(v) if isinstance(v, tuple) else "version" for k, v in a.params.items()}}
                            for a in policy.ACTIONS.values()], "never": policy.NEVER}

    @app.get("/api/sandbox")
    def sandbox_list(_: str = Depends(session)):
        return sandbox.listing()

    @app.post("/api/sandbox")
    def sandbox_check(body: SandboxCheck, _: str = Depends(session)):
        result = sandbox.check(body.scenario, body.action, body.params)
        if result is None:
            raise HTTPException(404, "Unknown scenario.")
        return result

    @app.get("/api/sandbox/{scenario}/report.pdf")
    def sandbox_pdf(scenario: str, _: str = Depends(session)):
        example = next((s["example"] for s in sandbox.listing() if s["id"] == scenario), None)
        if not example:
            raise HTTPException(404, "No report for this situation.")
        return pdf_response(example["report"])

    app.mount("/", StaticFiles(directory=WEB, html=True))
    return app, session
