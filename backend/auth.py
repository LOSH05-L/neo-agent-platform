import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import urllib.parse
import urllib.request
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from dotenv import load_dotenv
load_dotenv()

DB_PATH = os.getenv("NEO_AUTH_DB", "neo_users.db")
JWT_SECRET = os.getenv("NEO_JWT_SECRET", "change-this-in-production-neo-secret")
JWT_TTL_SECONDS = int(os.getenv("NEO_JWT_TTL", "604800"))  # 7 days

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
MICROSOFT_CLIENT_ID = os.getenv("MICROSOFT_CLIENT_ID", "")
MICROSOFT_CLIENT_SECRET = os.getenv("MICROSOFT_CLIENT_SECRET", "")
GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET", "")

router = APIRouter(prefix="/auth", tags=["auth"])
bearer_scheme = HTTPBearer(auto_error=False)


def _init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                password_hash TEXT,
                provider TEXT NOT NULL DEFAULT 'manual',
                github_token TEXT,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.commit()


_init_db()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def create_jwt(user_id: int, email: str, name: str, provider: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(
        json.dumps(
            {
                "sub": str(user_id),
                "email": email,
                "name": name,
                "provider": provider,
                "exp": int(time.time()) + JWT_TTL_SECONDS,
            }
        ).encode()
    )
    sig = _b64url(
        hmac.new(JWT_SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    )
    return f"{header}.{payload}.{sig}"


def verify_jwt(token: str) -> dict:
    try:
        header, payload, sig = token.split(".")
        expected = _b64url(
            hmac.new(JWT_SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig, expected):
            raise ValueError("Invalid signature")
        data = json.loads(_b64url_decode(payload).decode())
        if data.get("exp", 0) < int(time.time()):
            raise ValueError("Token expired")
        return data
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in.",
        ) from exc


def _hash_password(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000)
    return f"{salt}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        salt, hex_hash = stored.split("$", 1)
        return hmac.compare_digest(_hash_password(password, salt), stored)
    except Exception:
        return False


def get_current_user(
    creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    request: Request = None,
) -> dict:
    token = creds.credentials if creds else None
    if not token and request is not None:
        token = request.query_params.get("token")
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to generate or access projects.",
        )
    claims = verify_jwt(token)
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT id, email, name, provider, github_token FROM users WHERE id = ?",
            (int(claims["sub"]),),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="User session not found.")
    return {
        "id": row[0],
        "email": row[1],
        "name": row[2],
        "provider": row[3],
        "github_token": row[4] or "",
    }


def _upsert_oauth_user(email: str, name: str, provider: str, github_token: str = "") -> dict:
    now = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT id, email, name, provider, github_token FROM users WHERE email = ?", (email,)).fetchone()
        if row:
            new_gh = github_token or row[4] or ""
            conn.execute(
                "UPDATE users SET name = ?, provider = ?, github_token = ? WHERE id = ?",
                (name or row[2], provider, new_gh, row[0]),
            )
            conn.commit()
            uid = row[0]
        else:
            cur = conn.execute(
                "INSERT INTO users (email, name, password_hash, provider, github_token, created_at) VALUES (?, ?, NULL, ?, ?, ?)",
                (email, name, provider, github_token, now),
            )
            conn.commit()
            uid = cur.lastrowid
    token = create_jwt(uid, email, name, provider)
    return {"token": token, "user": {"id": uid, "email": email, "name": name, "provider": provider}}


class RegisterRequest(BaseModel):
    email: str
    password: str
    name: Optional[str] = None
    github_token: Optional[str] = None


class LoginRequest(BaseModel):
    email: str
    password: str
    github_token: Optional[str] = None


@router.post("/register")
def register(body: RegisterRequest):
    email = body.email.strip().lower()
    if not email or len(body.password) < 6:
        raise HTTPException(status_code=400, detail="Valid email and password (min 6 chars) required.")
    name = (body.name or email.split("@")[0]).strip()
    pw_hash = _hash_password(body.password)
    with sqlite3.connect(DB_PATH) as conn:
        if conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
            raise HTTPException(status_code=409, detail="Account already exists. Please sign in.")
        cur = conn.execute(
            "INSERT INTO users (email, name, password_hash, provider, github_token, created_at) VALUES (?, ?, ?, 'manual', ?, ?)",
            (email, name, pw_hash, body.github_token or "", int(time.time())),
        )
        conn.commit()
        uid = cur.lastrowid
    token = create_jwt(uid, email, name, "manual")
    return {"token": token, "user": {"id": uid, "email": email, "name": name, "provider": "manual"}}


@router.post("/login")
def login(body: LoginRequest):
    email = body.email.strip().lower()
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute(
            "SELECT id, email, name, password_hash, provider, github_token FROM users WHERE email = ?",
            (email,),
        ).fetchone()
        if not row or not row[3] or not _verify_password(body.password, row[3]):
            raise HTTPException(status_code=401, detail="Invalid email or password.")
        if body.github_token:
            conn.execute("UPDATE users SET github_token = ? WHERE id = ?", (body.github_token, row[0]))
            conn.commit()
    token = create_jwt(row[0], row[1], row[2], row[4])
    return {"token": token, "user": {"id": row[0], "email": row[1], "name": row[2], "provider": row[4]}}


@router.get("/me")
def me(user: dict = Depends(get_current_user)):
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "provider": user["provider"],
        "has_github_token": bool(user["github_token"]),
    }


def _http_post_json(url: str, data: dict, headers: Optional[dict] = None) -> dict:
    encoded = urllib.parse.urlencode(data).encode()
    req_headers = {"Accept": "application/json", "User-Agent": "NEO-Platform"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=encoded, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def _http_get_json(url: str, headers: Optional[dict] = None) -> dict:
    req_headers = {"Accept": "application/json", "User-Agent": "NEO-Platform"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def _public_base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
    host = request.headers.get("x-forwarded-host", request.headers.get("host", "")).split(",")[0].strip()
    return f"{proto}://{host}".rstrip("/") if host else str(request.base_url).rstrip("/")

@router.get("/oauth/{provider}/login")
def oauth_login(provider: str, request: Request):
    base_url = _public_base_url(request)
    callback = f"{base_url}/auth/oauth/{provider}/callback"

    if provider == "google":
        if not GOOGLE_CLIENT_ID:
            raise HTTPException(status_code=501, detail="Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env")
        params = urllib.parse.urlencode({
            "client_id": GOOGLE_CLIENT_ID,
            "redirect_uri": callback,
            "response_type": "code",
            "scope": "openid email profile",
            "prompt": "select_account",
        })
        return RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")

    if provider == "microsoft":
        if not MICROSOFT_CLIENT_ID:
            raise HTTPException(status_code=501, detail="Set MICROSOFT_CLIENT_ID and MICROSOFT_CLIENT_SECRET in .env")
        params = urllib.parse.urlencode({
            "client_id": MICROSOFT_CLIENT_ID,
            "redirect_uri": callback,
            "response_type": "code",
            "scope": "openid email profile User.Read",
        })
        return RedirectResponse(f"https://login.microsoftonline.com/common/oauth2/v2.0/authorize?{params}")

    if provider == "github":
        if not GITHUB_CLIENT_ID:
            raise HTTPException(status_code=501, detail="Set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET in .env")
        params = urllib.parse.urlencode({
            "client_id": GITHUB_CLIENT_ID,
            "redirect_uri": callback,
            "scope": "read:user user:email repo",
        })
        return RedirectResponse(f"https://github.com/login/oauth/authorize?{params}")

    raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider}")


@router.get("/oauth/{provider}/callback")
def oauth_callback(provider: str, code: str, request: Request):
    base_url = _public_base_url(request)
    callback = f"{base_url}/auth/oauth/{provider}/callback"
    gh_token = ""

    if provider == "google":
        tok = _http_post_json(
            "https://oauth2.googleapis.com/token",
            {
                "code": code,
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "redirect_uri": callback,
                "grant_type": "authorization_code",
            },
        )
        profile = _http_get_json(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            {"Authorization": f"Bearer {tok['access_token']}"},
        )
        email = profile["email"].lower()
        name = profile.get("name") or email.split("@")[0]

    elif provider == "microsoft":
        tok = _http_post_json(
            "https://login.microsoftonline.com/common/oauth2/v2.0/token",
            {
                "code": code,
                "client_id": MICROSOFT_CLIENT_ID,
                "client_secret": MICROSOFT_CLIENT_SECRET,
                "redirect_uri": callback,
                "grant_type": "authorization_code",
            },
        )
        profile = _http_get_json(
            "https://graph.microsoft.com/v1.0/me",
            {"Authorization": f"Bearer {tok['access_token']}"},
        )
        email = (profile.get("mail") or profile.get("userPrincipalName") or "").lower()
        name = profile.get("displayName") or email.split("@")[0]

    elif provider == "github":
        tok = _http_post_json(
            "https://github.com/login/oauth/access_token",
            {
                "code": code,
                "client_id": GITHUB_CLIENT_ID,
                "client_secret": GITHUB_CLIENT_SECRET,
                "redirect_uri": callback,
            },
        )
        gh_token = tok["access_token"]
        profile = _http_get_json(
            "https://api.github.com/user",
            {"Authorization": f"Bearer {gh_token}"},
        )
        email = (profile.get("email") or "").lower()
        if not email:
            emails = _http_get_json(
                "https://api.github.com/user/emails",
                {"Authorization": f"Bearer {gh_token}"},
            )
            primary = next((e["email"] for e in emails if e.get("primary")), None)
            email = (primary or f"{profile['login']}@users.noreply.github.com").lower()
        name = profile.get("name") or profile.get("login") or "GitHub User"
    else:
        raise HTTPException(status_code=400, detail="Unsupported OAuth provider.")

    auth_data = _upsert_oauth_user(email=email, name=name, provider=provider, github_token=gh_token)
    frag = urllib.parse.urlencode({"neo_token": auth_data["token"]})
    return RedirectResponse(f"{base_url}/#{frag}")
