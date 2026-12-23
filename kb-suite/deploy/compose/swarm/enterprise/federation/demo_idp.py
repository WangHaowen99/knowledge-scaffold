"""Synthetic employee provider for explicitly enabled, isolated demonstrations."""

import argparse
import base64
import hashlib
import html
import json
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

PEOPLE = {"owner": "示例甲", "reader": "示例乙"}
SUBJECTS = {
    "owner": "af023328-1ac5-4f3c-9b45-e9da6d4692ad",
    "reader": "c47d532a-c0f9-4053-8ef0-acc8e88f4feb",
}
# Synthetic profiles expose both fields so tests can distinguish their mappings.
INTRANET_UUIDS = {"owner": "uuid~b3duZXI", "reader": "uuid~cmVhZGVy"}
GLOBAL_SUBJECTS = {
    "owner": "300012345678901",
    "reader": "300012345678902",
}
BASE = "/saaslogin1/oauth2"
SSO_COOKIE = "demo_employee_session"
OIDC_AUDIENCE = "egress_gateway"


def connections(port: int, web_port: int, *, include_oidc: bool = False,
                handoff_access_token: bool = False, intranet_profile: bool = False,
                organization_id: str = "org_a") -> dict:
    origin = f"http://127.0.0.1:{port}"
    callback = f"http://127.0.0.1:{web_port}/idp/v1/auth/federation"

    def client(key, label):
        return dict(connection_id=key, name=label, organization_id=organization_id,
                    client_id=f"demo-{key}", client_secret=secrets.token_urlsafe(32),
                    redirect_uri=f"{callback}/{key}/callback",
                    flow="server_code", surface="user")

    oauth = client("profile", "企业登录 · OAuth 2.0")
    issuer = urljoin(origin, BASE)
    oauth.update(provider_type="oauth2_userinfo", issuer=issuer, handoff_access_token=handoff_access_token,
                 authorization_endpoint=f"{issuer}/authorize",
                 logout_endpoint=f"{origin}/logout",
                 token_endpoint=f"{issuer}/accesstoken",
                 userinfo_endpoint=f"{issuer}/userinfo",
                 scope="base.profile", display="page", userinfo_auth="query", pkce=False,
                 tenant_field="tenantId", expected_tenant="sample-tenant",
                 subject_field="uuid", user_id_strategy="external_subject",
                 name_fields=["displayName", "cn", "givenName", "uid"])
    if intranet_profile:
        oauth["subject_prefix"] = "uuid~"
    if not include_oidc:
        return {"connections": [oauth]}
    oidc = client("oidc", "企业登录 · OIDC")
    oidc.update(issuer=f"{origin}/oidc", scope="openid profile", handoff_access_token=False)
    oidc["access_token_audience"] = OIDC_AUDIENCE
    return {"connections": [oidc, oauth]}


def matches_demo(config, port, web_port, *, intranet_profile=False):
    """Allow either handoff setting, but only for the isolated local demo endpoints."""
    entries = config.get("connections") if isinstance(config, dict) else None
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        return False
    client = entries[0]
    handoff = client.get("handoff_access_token", False)
    org = client.get("organization_id")
    if org not in ("workswarm", "org_a"):
        return False
    sample, = connections(port, web_port, handoff_access_token=handoff,
                          intranet_profile=intranet_profile, organization_id=org)["connections"]
    if intranet_profile and client.get("subject_field") == "globalUserID":
        # An explicitly configured older demo keeps its original field until reconfigured.
        sample["subject_field"] = "globalUserID"
        sample.pop("subject_prefix")
    return isinstance(handoff, bool) and (
        dict(client, client_secret=None, handoff_access_token=handoff) == dict(sample, client_secret=None)
    )


def init_employees(directory: Path) -> None:
    for person in PEOPLE:
        path = directory / f"pw-{person}"
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(secrets.token_urlsafe(12) + "\n")


def load_employees(directory: Path) -> dict[str, str]:
    return {name: (directory / f"pw-{name}").read_text(encoding="utf-8").strip() for name in PEOPLE}


def create_app(config: dict, passwords: dict[str, str], intranet_profile: bool = False):
    # Generating an isolated connection on the deployment host needs only Python.
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import HTMLResponse, RedirectResponse
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    if passwords.keys() != PEOPLE.keys() or not all(passwords.values()):
        raise ValueError("Initialize the two synthetic employee accounts first")
    page = Path(__file__).with_name("demo_login.html").read_text(encoding="utf-8")
    assets = Path(__file__).with_name("login")
    page = page.replace("/*LOGIN_THEME*/", (assets / "theme.css").read_text(encoding="utf-8"))
    page = page.replace("<!--BLUEPRINT-->", (assets / "blueprint.svg").read_text(encoding="utf-8"))
    clients = {c["connection_id"]: c for c in config["connections"]}
    oidc, oauth = clients.get("oidc"), clients["profile"]
    issuer = oidc["issuer"] if oidc else None
    app = FastAPI(openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048) if oidc else None
    kid = secrets.token_hex(8)
    codes, tokens, sessions = {}, {}, {}
    callback = urlsplit(oauth["redirect_uri"])
    workbench = f"{callback.scheme}://{callback.netloc}/"
    native_login = urljoin(workbench, "auth")
    page = page.replace("<!--NATIVE_LOGIN_URL-->", html.escape(native_login, quote=True))
    origin = oauth["issuer"].removesuffix(BASE)

    @app.middleware("http")
    async def privacy(request, call_next):
        response = await call_next(request)
        # Same-origin forms need their Origin header. Leave no referrer on redirects.
        login_form = request.url.path.endswith("/authorize") and response.status_code in (200, 401)
        policy = "same-origin" if login_form else "no-referrer"
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": policy, "X-Frame-Options": "DENY"})
        return response

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    async def metadata():
        return dict(issuer=issuer, authorization_endpoint=f"{issuer}/authorize",
                    token_endpoint=f"{issuer}/token", jwks_uri=f"{issuer}/keys",
                    code_challenge_methods_supported=["S256"],
                    token_endpoint_auth_methods_supported=["client_secret_post"])

    async def keys():
        key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
        return {"keys": [dict(key, kid=kid, use="sig", alg="RS256")]}

    def require(condition):
        if not condition:
            raise HTTPException(400, "Invalid demo login request")

    def put(store, value, seconds=60):
        now = time.monotonic()
        for old in [k for k, (end, _) in store.items() if end <= now]:
            del store[old]
        key = secrets.token_urlsafe(32)
        store[key] = (now + seconds, value)
        return key

    def take(store, key):
        end, value = store.pop(key, (0, None))
        require(end > time.monotonic())
        return value

    @app.get("/logout")
    async def logout(request: Request):
        require(request.query_params.get("redirect") == workbench)
        sessions.pop(request.cookies.get(SSO_COOKIE), None)
        response = RedirectResponse(workbench, 303)
        response.delete_cookie(SSO_COOKIE, httponly=True, samesite="lax")
        return response

    @app.api_route(f"{BASE}/authorize", methods=["GET", "POST"])
    async def authorize(request: Request):
        client = oidc if request.url.path.startswith("/oidc/") else oauth
        q = request.query_params
        require(q.get("response_type") == "code" and q.get("state")
                and all(q.get(k) == client[k] for k in ("scope", "client_id", "redirect_uri")))
        if client.get("pkce", True):
            require(q.get("code_challenge_method") == "S256" and q.get("code_challenge"))
        if client is oidc:
            require(q.get("nonce"))
        elif client.get("display"):
            require(q.get("display") == client["display"])
        result = {"state": q["state"]}
        if request.method == "GET":
            end, person = sessions.get(request.cookies.get(SSO_COOKIE), (0, None))
            if client is oidc or end <= time.monotonic():
                return HTMLResponse(page)
        else:
            require(request.headers.get("origin", origin) == origin)
            form = await request.form()
            if form.get("action") == "cancel":
                result.update(error="access_denied")
                return RedirectResponse(client["redirect_uri"] + "?" + urlencode(result), 303)
            person = str(form.get("username", "")).strip()
            password = str(form.get("password", ""))
            if person not in passwords or not secrets.compare_digest(password.encode(), passwords[person].encode()):
                return HTMLResponse(page.replace("<!--ERROR-->", "企业账号或密码有误，请重新输入。"), 401)
        result.update(code=put(codes, (client, person, q.get("nonce"), q.get("code_challenge"))))
        response = RedirectResponse(client["redirect_uri"] + "?" + urlencode(result), 303)
        if client is oauth and request.method == "POST":
            sessions.pop(request.cookies.get(SSO_COOKIE), None)
            response.set_cookie(SSO_COOKIE, put(sessions, person, 1800), max_age=1800,
                                httponly=True, samesite="lax")
        return response

    @app.post(f"{BASE}/accesstoken")
    async def token(request: Request):
        form = await request.form()
        client, person, nonce, challenge = take(codes, form.get("code"))
        require((client is oidc) == request.url.path.startswith("/oidc/"))
        require(form.get("grant_type") == "authorization_code"
                and all(form.get(k) == client[k] for k in ("client_id", "redirect_uri", "client_secret")))
        if challenge:
            digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
            require(base64.urlsafe_b64encode(digest).decode().rstrip("=") == challenge)
        if client is oauth:
            if intranet_profile:
                # Intranet-style providers report an absolute epoch-millisecond
                # expiry. The directory must accept the token for the same interval.
                lifetime = 1800
                return {"access_token": put(tokens, person, seconds=lifetime), "token_type": "Bearer",
                        "expires_in": int(time.time() * 1000) + lifetime * 1000}
            return {"access_token": put(tokens, person), "token_type": "Bearer", "expires_in": 60}
        now = int(time.time())

        def sign(**claims):
            payload = dict(iss=issuer, sub=SUBJECTS[person], iat=now, exp=now + 300, **claims)
            return jwt.encode(payload, private, algorithm="RS256", headers={"kid": kid})

        return {
            "token_type": "Bearer", "expires_in": 300,
            "id_token": sign(aud=client["client_id"], nonce=nonce,
                             name="OIDC · " + PEOPLE[person], preferred_username=person),
            "access_token": sign(aud=client["access_token_audience"], azp=client["client_id"]),
        }

    @app.get(f"{BASE}/userinfo")
    async def userinfo(request: Request):
        if oauth["userinfo_auth"] == "query":
            q = request.query_params
            require(q.get("client_id") == oauth["client_id"] and q.get("scope") == oauth["scope"])
            key = q.get("access_token")
        else:
            header = request.headers.get("authorization", "")
            require(header.startswith("Bearer ") and not request.query_params)
            key = header[7:]
        # Codes are single use. A bearer token remains valid for subsequent MCP requests.
        end, person = tokens.get(key, (0, None))
        require(end > time.monotonic())
        if intranet_profile:
            return dict(displayName=f"cn={PEOPLE[person]},en=Demo {person.title()}",
                        email=f"{person}@example.com", employeeType="STAFF",
                        globalUserID=GLOBAL_SUBJECTS[person], telephoneNumber="+86 10000000000",
                        tenantId="sample-tenant", uid=person,
                        uuid=INTRANET_UUIDS[person])
        return dict(uuid=SUBJECTS[person], tenantId="sample-tenant", displayName="OAuth · " + PEOPLE[person],
                    cn=PEOPLE[person], givenName=PEOPLE[person], uid=person)

    if oidc:
        app.get("/oidc/.well-known/openid-configuration")(metadata)
        app.get("/oidc/keys")(keys)
        app.api_route("/oidc/authorize", methods=["GET", "POST"])(authorize)
        app.post("/oidc/token")(token)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "serve"])
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--port", type=int, default=49100)
    parser.add_argument("--web-port", type=int, default=49012)
    parser.add_argument("--compose", action="store_true", help="Use the loopback-published Compose listener")
    parser.add_argument("--handoff-access-token", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                        help="Hand off the employee access token in the generated init configuration "
                             "(default: off; init only)")
    parser.add_argument("--intranet", action="store_true",
                        help="Model intranet-style providers: the uuid value carries a uuid~ prefix, "
                             "globalUserID is a bare numeric ID, and expires_in is an absolute "
                             "epoch-millisecond expiry (apply the same flag to init and serve)")
    args = parser.parse_args()
    path = args.directory / "connections.json"
    if args.command == "init":
        args.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            json.dump(connections(args.port, args.web_port,
                                  handoff_access_token=getattr(args, "handoff_access_token", False),
                                  intranet_profile=args.intranet),
                      out, indent=2, ensure_ascii=False)
        init_employees(args.directory)
        return
    if hasattr(args, "handoff_access_token"):
        parser.error("--[no-]handoff-access-token only applies to init")
    config = json.loads(path.read_text())
    # Never start a simulation against a real configuration.
    if not matches_demo(config, args.port, args.web_port, intranet_profile=args.intranet):
        parser.error("Use an isolated configuration created by init with the same ports")
    import uvicorn

    uvicorn.run(create_app(config, load_employees(args.directory), intranet_profile=args.intranet),
                host="0.0.0.0" if args.compose else "127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
