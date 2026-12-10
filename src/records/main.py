import argparse
import json
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path
from email.message import EmailMessage
import os
import socket
import smtplib
import ssl
import sys
from typing import Annotated, NamedTuple
from urllib.parse import quote
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi import Path as FastAPIPath
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlmodel import Session

from records.auth import (
    AuthRateLimiter,
    SESSION_MAX_AGE_SECONDS,
    create_password_reset_token,
    create_session_token,
    hash_password,
    password_reset_token_is_valid,
    session_token_is_valid,
    verify_password,
)
from records import integrations
from records import repo
from records.db import UPLOAD_DIR, get_session, init_db
from records.models import Entry


BASE_DIR = Path(__file__).resolve().parent
MAX_UPLOAD_SIZE = 10 * 1024 * 1024
ALLOWED_UPLOAD_TYPES = {
    "image/jpeg": (".jpg", lambda header: header.startswith(b"\xff\xd8\xff")),
    "image/png": (".png", lambda header: header.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/webp": (".webp", lambda header: len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP"),
    "image/gif": (".gif", lambda header: header.startswith((b"GIF87a", b"GIF89a"))),
    "application/pdf": (".pdf", lambda header: header.startswith(b"%PDF-")),
}
PASSWORD_HASH = os.environ.get("RECORDS_PASSWORD_HASH", "")
SESSION_SECRET = os.environ.get("RECORDS_SESSION_SECRET", "")
PUBLIC_PATHS = {"/login", "/forgot-password", "/reset-password"}
SESSION_COOKIE_NAME = "records_session"
PASSWORD_SETTING_KEY = "password_hash"
RECOVERY_EMAIL = os.environ.get("RECORDS_RECOVERY_EMAIL", "").strip().lower()
SMTP_HOST = os.environ.get("RECORDS_SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("RECORDS_SMTP_PORT", "587"))
SMTP_USERNAME = os.environ.get("RECORDS_SMTP_USERNAME", "")
SMTP_PASSWORD = os.environ.get("RECORDS_SMTP_PASSWORD", "")
SMTP_FROM_EMAIL = os.environ.get("RECORDS_SMTP_FROM_EMAIL", SMTP_USERNAME or RECOVERY_EMAIL)
SMTP_USE_TLS = os.environ.get("RECORDS_SMTP_TLS", "1") != "0"
SMTP_USE_SSL = os.environ.get("RECORDS_SMTP_SSL", "0") == "1"
SMTP_VERIFY_TLS = os.environ.get("RECORDS_SMTP_VERIFY_TLS", "1") != "0"
PUBLIC_URL = os.environ.get("RECORDS_PUBLIC_URL", "").rstrip("/")
TRUSTED_PROXY_HOSTS = frozenset({"127.0.0.1", "::1"})
WILDCARD_HOSTS = frozenset({"0.0.0.0", "::"})
rate_limiter = AuthRateLimiter()
_cached_password_hash: str | None = None

@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    with get_session() as session:
        if load_password_hash_cache(session) and not SESSION_SECRET:
            raise RuntimeError("RECORDS_SESSION_SECRET is required when auth or password reset email is configured")
    yield


app = FastAPI(title="Records", lifespan=lifespan)
if PASSWORD_HASH or RECOVERY_EMAIL:
    if not SESSION_SECRET:
        raise RuntimeError("RECORDS_SESSION_SECRET is required when auth or password reset email is configured")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.filters["date"] = repo.format_datetime
templates.env.globals["split_tags"] = repo.split_tags
templates.env.globals["is_safe_http_url"] = repo.is_safe_http_url

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; "
        "img-src 'self' https: data:; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "frame-ancestors 'none'; "
        "base-uri 'none'; "
        "form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def get_lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return None


def print_startup_urls(host: str, port: int) -> None:
    is_wildcard = host in WILDCARD_HOSTS
    display_host = "127.0.0.1" if is_wildcard else host
    print(f"Records running at: http://{display_host}:{port}")
    if is_wildcard:
        lan_ip = get_lan_ip()
        if lan_ip:
            print(f"Phone/LAN URL:      http://{lan_ip}:{port}")


def session_dep():
    with get_session() as session:
        yield session


SessionDep = Annotated[Session, Depends(session_dep)]


def auth_is_public_path(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith("/static/")


def safe_next_url(value: str | None) -> str:
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return "/"


def request_is_authenticated(request: Request, password_hash: str) -> bool:
    return session_token_is_valid(request.cookies.get(SESSION_COOKIE_NAME), SESSION_SECRET, password_hash)


def set_auth_cookie(response: Response, password_hash: str) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        create_session_token(SESSION_SECRET, password_hash),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="strict",
        secure=os.environ.get("RECORDS_COOKIE_SECURE", "0") == "1",
    )


def load_password_hash_cache(session: Session) -> str:
    global _cached_password_hash
    _cached_password_hash = repo.get_setting(session, PASSWORD_SETTING_KEY) or PASSWORD_HASH
    return _cached_password_hash


def set_password_hash(session: Session, new_hash: str) -> None:
    global _cached_password_hash
    repo.set_setting(session, PASSWORD_SETTING_KEY, new_hash)
    _cached_password_hash = new_hash


def current_password_hash(session: Session | None = None) -> str:
    if _cached_password_hash is not None:
        return _cached_password_hash
    if session is not None:
        return load_password_hash_cache(session)
    with get_session() as db_session:
        return load_password_hash_cache(db_session)


def login_rate_limit_key(request: Request) -> str:
    client_host = request.client.host if request.client and request.client.host else ""
    if client_host in TRUSTED_PROXY_HOSTS:
        tailscale_user = request.headers.get("Tailscale-User-Login", "").strip().lower()
        if tailscale_user:
            return f"ts:{tailscale_user}"
    if client_host:
        return f"ip:{client_host}"
    return "global"


def has_valid_public_url() -> bool:
    return PUBLIC_URL.startswith(("http://", "https://"))


def recovery_email_is_configured() -> bool:
    return bool(RECOVERY_EMAIL and SMTP_HOST and SMTP_FROM_EMAIL and has_valid_public_url())


def normalize_email(value: str) -> str:
    return value.strip().lower()


def absolute_url(path: str) -> str:
    if not has_valid_public_url():
        raise RuntimeError("RECORDS_PUBLIC_URL must be an http:// or https:// URL")
    return f"{PUBLIC_URL}{path}"


def reset_token_is_valid(token: str, session: Session) -> bool:
    return bool(
        RECOVERY_EMAIL
        and password_reset_token_is_valid(token, SESSION_SECRET, RECOVERY_EMAIL, current_password_hash(session))
    )


def send_password_reset_email(to_email: str, reset_url: str) -> None:
    message = EmailMessage()
    message["Subject"] = "Reset your Records password"
    message["From"] = SMTP_FROM_EMAIL
    message["To"] = to_email
    message.set_content(
        "\n".join(
            [
                "Use this link to reset your Records password:",
                "",
                reset_url,
                "",
                "This link expires in 30 minutes.",
                "If you did not request this, you can ignore this email.",
            ]
        )
    )

    smtp_class = smtplib.SMTP_SSL if SMTP_USE_SSL else smtplib.SMTP
    with smtp_class(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
        if SMTP_USE_TLS and not SMTP_USE_SSL:
            context = ssl.create_default_context() if SMTP_VERIFY_TLS else ssl._create_unverified_context()
            smtp.starttls(context=context)
        if SMTP_USERNAME or SMTP_PASSWORD:
            smtp.login(SMTP_USERNAME, SMTP_PASSWORD)
        smtp.send_message(message)


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.scope.get("path", "")
    if auth_is_public_path(path):
        return await call_next(request)
    password_hash = current_password_hash()
    if not password_hash:
        return await call_next(request)
    if request_is_authenticated(request, password_hash):
        return await call_next(request)
    next_url = safe_next_url(path)
    query_string = request.scope.get("query_string", b"").decode("latin-1")
    if query_string:
        next_url = f"{next_url}?{query_string}"
    return redirect(f"/login?next={quote(next_url, safe='')}")


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    return response


app.add_middleware(GZipMiddleware, minimum_size=500)


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def is_image_attachment(entry) -> bool:
    return bool(entry.document_content_type and entry.document_content_type.startswith("image/"))


templates.env.globals["is_image_attachment"] = is_image_attachment


def time_of_day_greeting() -> str:
    hour = datetime.now().astimezone().hour
    if hour < 12:
        return "Good morning."
    if hour < 17:
        return "Good afternoon."
    return "Good evening."


def entry_visual_kind(entry) -> str:
    if entry.document_filename and not repo.is_safe_http_url(entry.image_url):
        return "document"
    if entry.category and integrations.category_lookup_kind(entry.category.name) == "vinyl":
        return "vinyl"
    return "book"


templates.env.globals["entry_visual_kind"] = entry_visual_kind


class SavedUpload(NamedTuple):
    filename: str
    original_name: str
    content_type: str


def save_upload(upload: UploadFile | None) -> SavedUpload | None:
    if upload is None or not upload.filename:
        return None

    content_type = upload.content_type or ""
    upload_spec = ALLOWED_UPLOAD_TYPES.get(content_type)
    if upload_spec is None:
        raise HTTPException(status_code=400, detail="Upload must be a JPG, PNG, WebP, GIF, or PDF file")
    suffix, matches_magic_bytes = upload_spec

    stored_name = f"{uuid4().hex}{suffix}"
    target = UPLOAD_DIR / stored_name
    size = 0
    too_large = False
    try:
        first_chunk = upload.file.read(1024 * 1024)
        if not matches_magic_bytes(first_chunk[:12]):
            raise HTTPException(status_code=400, detail="Upload contents do not match the declared file type")
        with target.open("wb") as output:
            chunk = first_chunk
            while chunk:
                size += len(chunk)
                if size > MAX_UPLOAD_SIZE:
                    too_large = True
                    break
                output.write(chunk)
                chunk = upload.file.read(1024 * 1024)
    finally:
        upload.file.close()
    if too_large:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Upload must be 10 MB or smaller")

    return SavedUpload(stored_name, Path(upload.filename).name, content_type)


def remove_upload(filename: str) -> None:
    if filename:
        (UPLOAD_DIR / filename).unlink(missing_ok=True)


@contextmanager
def managed_upload(upload: UploadFile | None):
    saved = save_upload(upload)
    try:
        yield saved
    except Exception:
        if saved:
            remove_upload(saved.filename)
        raise


def wants_partial(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, session: SessionDep, next: str = "/"):
    password_hash = current_password_hash(session)
    auth_enabled = bool(password_hash)
    if auth_enabled and request_is_authenticated(request, password_hash):
        return redirect(safe_next_url(next))
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": "", "next": safe_next_url(next), "auth_enabled": auth_enabled},
    )


@app.post("/login")
def login(request: Request, session: SessionDep, password: Annotated[str, Form()], next: Annotated[str, Form()] = "/"):
    password_hash = current_password_hash(session)
    if not password_hash:
        return redirect("/")
    rate_key = login_rate_limit_key(request)
    retry_after = rate_limiter.acquire_login_attempt(rate_key)
    if retry_after is not None:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "error": "Too many failed login attempts. Try again later.",
                "next": safe_next_url(next),
                "auth_enabled": True,
            },
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    succeeded = False
    try:
        succeeded = verify_password(password, password_hash)
    finally:
        rate_limiter.complete_login_attempt(rate_key, succeeded=succeeded)
    if succeeded:
        response = redirect(safe_next_url(next))
        set_auth_cookie(response, password_hash)
        return response
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": "That password did not match.", "next": safe_next_url(next), "auth_enabled": True},
        status_code=401,
    )


@app.post("/logout")
def logout(request: Request):
    response = redirect("/login")
    response.delete_cookie(SESSION_COOKIE_NAME)
    return response


@app.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_form(request: Request):
    return templates.TemplateResponse(
        request,
        "forgot_password.html",
        {"error": "", "sent": False, "email_configured": recovery_email_is_configured()},
    )


@app.post("/forgot-password", response_class=HTMLResponse)
def forgot_password(request: Request, session: SessionDep, email: Annotated[str, Form()]):
    if not recovery_email_is_configured():
        return templates.TemplateResponse(
            request,
            "forgot_password.html",
            {
                "error": "Password reset email is not configured on this server.",
                "sent": False,
                "email_configured": False,
            },
            status_code=400,
        )
    requested_email = normalize_email(email)
    if requested_email == RECOVERY_EMAIL:
        reset_slot = rate_limiter.acquire_password_reset_slot()
        if reset_slot is not None:
            token = create_password_reset_token(SESSION_SECRET, RECOVERY_EMAIL, current_password_hash(session))
            reset_url = absolute_url(f"/reset-password?token={quote(token, safe='')}")
            try:
                send_password_reset_email(RECOVERY_EMAIL, reset_url)
            except (OSError, smtplib.SMTPException):
                rate_limiter.release_password_reset_slot(reset_slot)
                return templates.TemplateResponse(
                    request,
                    "forgot_password.html",
                    {
                        "error": "The reset email could not be sent. Check the server mail settings.",
                        "sent": False,
                        "email_configured": True,
                    },
                    status_code=500,
                )
    return templates.TemplateResponse(
        request,
        "forgot_password.html",
        {"error": "", "sent": True, "email_configured": True},
    )


@app.get("/reset-password", response_class=HTMLResponse)
def reset_password_form(request: Request, session: SessionDep, token: str = ""):
    valid = reset_token_is_valid(token, session)
    return templates.TemplateResponse(
        request,
        "reset_password.html",
        {"error": "" if valid else "This reset link is invalid or expired.", "token": token, "valid": valid},
        status_code=200 if valid else 400,
    )


@app.post("/reset-password", response_class=HTMLResponse)
def reset_password(
    request: Request,
    session: SessionDep,
    token: Annotated[str, Form()],
    password: Annotated[str, Form()],
    confirm_password: Annotated[str, Form()],
):
    if not reset_token_is_valid(token, session):
        return templates.TemplateResponse(
            request,
            "reset_password.html",
            {"error": "This reset link is invalid or expired.", "token": token, "valid": False},
            status_code=400,
        )
    if len(password) < 8:
        return templates.TemplateResponse(
            request,
            "reset_password.html",
            {"error": "Use at least 8 characters.", "token": token, "valid": True},
            status_code=400,
        )
    if password != confirm_password:
        return templates.TemplateResponse(
            request,
            "reset_password.html",
            {"error": "The passwords did not match.", "token": token, "valid": True},
            status_code=400,
        )
    new_hash = hash_password(password)
    set_password_hash(session, new_hash)
    response = redirect("/")
    set_auth_cookie(response, new_hash)
    return response


@app.get("/", response_class=HTMLResponse)
def home(request: Request, session: SessionDep):
    entry_count = repo.count_entries(session)
    category_count = repo.count_categories(session)
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "greeting": time_of_day_greeting(),
            "entry_count": entry_count,
            "category_count": category_count,
        },
    )


@app.get("/listening-room", response_class=HTMLResponse)
def listening_room(
    request: Request, session: SessionDep, category_id: Annotated[int | None, Query(gt=0)] = None
):
    shelves = repo.list_categories_with_counts(session, sort_by="name")
    selected_shelf = next((cat for cat, _ in shelves if cat.id == category_id), None)
    if category_id is not None and selected_shelf is None:
        raise HTTPException(status_code=404, detail="Category not found")
    cover_urls = repo.recent_cover_urls_by_category(session, per_category=3)
    entry = repo.random_entry(session, category_id=category_id)
    total_in_scope = sum(count for cat, count in shelves if category_id is None or cat.id == category_id)
    return templates.TemplateResponse(
        request,
        "listening_room.html",
        {
            "entry": entry,
            "shelves": shelves,
            "cover_urls": cover_urls,
            "selected_category_id": category_id,
            "selected_shelf": selected_shelf,
            "can_flip": total_in_scope > 1,
        },
    )


def _pick_next_entry(
    session: Session, *, category_id: int | None = None, exclude_id: int | None = None
) -> tuple[Entry | None, bool]:
    entry = repo.random_entry(session, category_id=category_id, exclude_id=exclude_id)
    if entry is None and exclude_id is not None:
        return repo.get_shelf_entry(session, exclude_id, category_id=category_id), True
    return entry, False


@app.get("/listening-room/spotlight", response_class=HTMLResponse)
def listening_room_spotlight(
    request: Request,
    session: SessionDep,
    category_id: Annotated[int | None, Query(gt=0)] = None,
    exclude_id: Annotated[int | None, Query(gt=0)] = None,
):
    if category_id is not None and repo.get_category(session, category_id) is None:
        raise HTTPException(status_code=404, detail="Category not found")
    entry, exhausted = _pick_next_entry(session, category_id=category_id, exclude_id=exclude_id)
    return templates.TemplateResponse(
        request,
        "partials/room_piece.html",
        {"entry": entry, "selected_category_id": category_id, "can_flip": bool(entry and not exhausted)},
    )


@app.get("/broadsheet", response_class=HTMLResponse)
def broadsheet(request: Request, session: SessionDep):
    shelves = repo.list_categories_with_counts(session, sort_by="name")
    entry_count = sum(count for _, count in shelves)
    featured = repo.random_entry(session)
    recent = repo.recent_entries(session, limit=4)
    now = datetime.now().astimezone()
    return templates.TemplateResponse(
        request,
        "broadsheet.html",
        {
            "featured": featured,
            "can_shuffle": entry_count > 1,
            "shelves": shelves,
            "entry_count": entry_count,
            "recent": recent,
            "today_label": f"{now.strftime('%B')} {now.day}, {now.year}",
        },
    )


@app.get("/broadsheet/featured", response_class=HTMLResponse)
def broadsheet_featured(
    request: Request, session: SessionDep, exclude_id: Annotated[int | None, Query(gt=0)] = None
):
    featured, exhausted = _pick_next_entry(session, exclude_id=exclude_id)
    return templates.TemplateResponse(
        request,
        "partials/table_feature.html",
        {"featured": featured, "can_shuffle": bool(featured and not exhausted)},
    )


@app.get("/shelf", response_class=HTMLResponse)
def shelf(request: Request, session: SessionDep, category_id: Annotated[int | None, Query(gt=0)] = None):
    shelves = repo.list_categories_with_counts(session, sort_by="name")
    if category_id is not None:
        active_shelf = next((cat for cat, _ in shelves if cat.id == category_id), None)
        if active_shelf is None:
            raise HTTPException(status_code=404, detail="Category not found")
    else:
        active_shelf, _ = max(shelves, key=lambda shelf_with_count: shelf_with_count[1], default=(None, 0))

    if active_shelf is not None:
        spines, has_more = repo.list_shelf_spines(session, category_id=active_shelf.id, offset=0, limit=100)
        selected_entry = spines[0] if spines else None
    else:
        spines, has_more, selected_entry = [], False, None
    return templates.TemplateResponse(
        request,
        "shelf.html",
        {
            "shelves": shelves,
            "active_shelf": active_shelf,
            "spines": spines,
            "has_more": has_more,
            "next_offset": len(spines),
            "selected_entry": selected_entry,
            "can_random": len(spines) > 1 or has_more,
        },
    )


@app.get("/shelf/spines", response_class=HTMLResponse)
def shelf_spines(
    request: Request,
    session: SessionDep,
    category_id: Annotated[int, Query(gt=0)],
    offset: Annotated[int, Query(ge=0)] = 0,
):
    if repo.get_category(session, category_id) is None:
        raise HTTPException(status_code=404, detail="Category not found")
    spines, has_more = repo.list_shelf_spines(session, category_id=category_id, offset=offset, limit=100)
    return templates.TemplateResponse(
        request,
        "partials/spine_items.html",
        {
            "spines": spines,
            "category_id": category_id,
            "has_more": has_more,
            "next_offset": offset + len(spines),
            "selected_entry_id": None,
        },
    )


@app.get("/shelf/inspect/{entry_id}", response_class=HTMLResponse)
def shelf_inspect(
    request: Request,
    session: SessionDep,
    entry_id: Annotated[int, FastAPIPath(gt=0)],
    category_id: Annotated[int | None, Query(gt=0)] = None,
):
    entry = repo.get_shelf_entry(session, entry_id, category_id=category_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    return templates.TemplateResponse(request, "partials/spine_card.html", {"selected_entry": entry})


@app.get("/shelf/random", response_class=HTMLResponse)
def shelf_random(
    request: Request,
    session: SessionDep,
    category_id: Annotated[int, Query(gt=0)],
    exclude_id: Annotated[int | None, Query(gt=0)] = None,
):
    if repo.get_category(session, category_id) is None:
        raise HTTPException(status_code=404, detail="Category not found")
    entry, exhausted = _pick_next_entry(session, category_id=category_id, exclude_id=exclude_id)
    response = templates.TemplateResponse(
        request,
        "partials/spine_card.html",
        {"selected_entry": entry, "can_random": bool(entry and not exhausted)},
    )
    if entry is not None and not exhausted:
        response.headers["HX-Trigger"] = json.dumps({"spine-pick": entry.id})
    return response


@app.get("/stats", response_class=HTMLResponse)
def stats(request: Request, session: SessionDep):
    all_tags = repo.tag_counts(session)
    summary = repo.collection_stats(session, ranked_tag_counts=all_tags)
    categories = repo.top_categories(session)
    tags = all_tags[:12]
    creators = repo.top_creators(session)
    max_category_count = max((count for _, count in categories), default=0)
    max_tag_count = max((count for _, count in tags), default=0)
    max_creator_count = max((count for _, count in creators), default=0)
    return templates.TemplateResponse(
        request,
        "stats.html",
        {
            "stats": summary,
            "categories": categories,
            "tags": tags,
            "creators": creators,
            "max_category_count": max_category_count,
            "max_tag_count": max_tag_count,
            "max_creator_count": max_creator_count,
        },
    )


@app.get("/categories", response_class=HTMLResponse)
def categories(request: Request, session: SessionDep, q: str = "", sort: str = "created"):
    selected_sort = "name" if sort == "name" else "created"
    context = {
        "categories": repo.list_categories_with_counts(session, search=q, sort_by=selected_sort),
        "query": q,
        "sort": selected_sort,
    }
    template = "partials/category_list.html" if wants_partial(request) else "categories.html"
    return templates.TemplateResponse(
        request,
        template,
        context,
    )


@app.get("/categories/new", response_class=HTMLResponse)
def new_category(request: Request):
    return templates.TemplateResponse(request, "category_form.html", {"category": None, "error": ""})


@app.post("/categories")
def create_category(
    request: Request,
    session: SessionDep,
    name: Annotated[str, Form()],
    description: Annotated[str, Form()] = "",
):
    try:
        category = repo.create_category(session, name=name, description=description)
    except repo.DuplicateCategoryError as exc:
        return templates.TemplateResponse(
            request,
            "category_form.html",
            {"category": None, "error": str(exc)},
            status_code=400,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return redirect(f"/categories/{category.id}")


@app.get("/categories/{category_id}", response_class=HTMLResponse)
def category_detail(
    request: Request,
    session: SessionDep,
    category_id: int,
    creator: str = "",
    tag: str = "",
):
    category = repo.get_category(session, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="Category not found")
    entries = repo.list_entries(session, category_id=category_id, creator=creator, tag=tag)
    is_partial = wants_partial(request)
    context = {
        "category": category,
        "entries": entries,
        "selected_creator": creator,
        "selected_tag": tag,
    }
    if not is_partial:
        context["creators"] = repo.distinct_creators(session, category_id)
        context["tags"] = repo.distinct_tags(session, category_id)
    template = "partials/entry_list.html" if is_partial else "category_detail.html"
    return templates.TemplateResponse(request, template, context)


@app.get("/categories/{category_id}/edit", response_class=HTMLResponse)
def edit_category(request: Request, session: SessionDep, category_id: int):
    category = repo.get_category(session, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="Category not found")
    return templates.TemplateResponse(request, "category_form.html", {"category": category, "error": ""})


@app.post("/categories/{category_id}")
def update_category(
    request: Request,
    session: SessionDep,
    category_id: int,
    name: Annotated[str, Form()],
    description: Annotated[str, Form()] = "",
):
    try:
        category = repo.update_category(session, category_id, name=name, description=description)
    except repo.DuplicateCategoryError as exc:
        existing = repo.get_category(session, category_id)
        return templates.TemplateResponse(
            request,
            "category_form.html",
            {"category": existing, "error": str(exc)},
            status_code=400,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if category is None:
        raise HTTPException(status_code=404, detail="Category not found")
    return redirect(f"/categories/{category.id}")


@app.post("/categories/{category_id}/delete")
def delete_category(request: Request, session: SessionDep, category_id: int):
    category = repo.get_category(session, category_id)
    document_filenames = [entry.document_filename for entry in category.entries if entry.document_filename] if category else []
    repo.delete_category(session, category_id)
    for filename in document_filenames:
        remove_upload(filename)
    if wants_partial(request):
        return Response(status_code=200)
    return redirect("/categories")


@app.get("/entries/lookup", response_class=HTMLResponse)
def entry_lookup(
    request: Request,
    session: SessionDep,
    category_id: int | None = None,
    title: str = "",
    creator: str = "",
):
    category = repo.get_category(session, category_id) if category_id is not None else None
    candidates = integrations.lookup_candidates(category.name, title, creator) if category else []
    lookup_kind = integrations.category_lookup_kind(category.name) if category else ""
    return templates.TemplateResponse(
        request,
        "partials/lookup_results.html",
        {
            "candidates": candidates,
            "unsupported": bool(category and not lookup_kind),
            "title": title.strip(),
            "creator": creator.strip(),
        },
    )


@app.get("/entries/new", response_class=HTMLResponse)
def new_entry(request: Request, session: SessionDep, category_id: int | None = None):
    return templates.TemplateResponse(
        request,
        "entry_form.html",
        {"entry": None, "categories": repo.list_categories(session), "category_id": category_id},
    )


@app.post("/entries")
def create_entry(
    session: SessionDep,
    category_id: Annotated[int, Form()],
    title: Annotated[str, Form()],
    creator: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    tags: Annotated[str, Form()] = "",
    source_url: Annotated[str, Form()] = "",
    image_url: Annotated[str, Form()] = "",
    document: Annotated[UploadFile | None, File()] = None,
):
    if not title.strip():
        raise HTTPException(status_code=400, detail="Entry title is required")
    with managed_upload(document) as saved_upload:
        try:
            entry = repo.create_entry(
                session,
                category_id=category_id,
                title=title,
                creator=creator,
                notes=notes,
                tags=tags,
                source_url=source_url,
                image_url=image_url,
                document_filename=saved_upload.filename if saved_upload else "",
                document_original_name=saved_upload.original_name if saved_upload else "",
                document_content_type=saved_upload.content_type if saved_upload else "",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return redirect(f"/entries/{entry.id}")


@app.get("/entries/{entry_id}", response_class=HTMLResponse)
def entry_detail(request: Request, session: SessionDep, entry_id: int):
    entry = repo.get_entry(session, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    return templates.TemplateResponse(request, "entry_detail.html", {"entry": entry})


@app.get("/entries/{entry_id}/document")
def entry_document(session: SessionDep, entry_id: int):
    entry = repo.get_entry(session, entry_id)
    if entry is None or not entry.document_filename:
        raise HTTPException(status_code=404, detail="Document not found")
    path = UPLOAD_DIR / entry.document_filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Document file not found")
    return FileResponse(
        path,
        media_type=entry.document_content_type or "application/octet-stream",
        filename=entry.document_original_name or entry.document_filename,
        content_disposition_type="inline",
    )


@app.get("/entries/{entry_id}/edit", response_class=HTMLResponse)
def edit_entry(request: Request, session: SessionDep, entry_id: int):
    entry = repo.get_entry(session, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    return templates.TemplateResponse(
        request,
        "entry_form.html",
        {"entry": entry, "categories": repo.list_categories(session), "category_id": entry.category_id},
    )


@app.post("/entries/{entry_id}")
def update_entry(
    session: SessionDep,
    entry_id: int,
    category_id: Annotated[int, Form()],
    title: Annotated[str, Form()],
    creator: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    tags: Annotated[str, Form()] = "",
    source_url: Annotated[str, Form()] = "",
    image_url: Annotated[str, Form()] = "",
    document: Annotated[UploadFile | None, File()] = None,
):
    current_entry = repo.get_entry(session, entry_id)
    if current_entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    if not title.strip():
        raise HTTPException(status_code=400, detail="Entry title is required")
    old_document_filename = current_entry.document_filename
    with managed_upload(document) as saved_upload:
        try:
            entry = repo.update_entry(
                session,
                entry_id,
                category_id=category_id,
                title=title,
                creator=creator,
                notes=notes,
                tags=tags,
                source_url=source_url,
                image_url=image_url,
                document_filename=saved_upload.filename if saved_upload else None,
                document_original_name=saved_upload.original_name if saved_upload else None,
                document_content_type=saved_upload.content_type if saved_upload else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if entry is None:
            raise HTTPException(status_code=404, detail="Entry not found")
    if saved_upload:
        remove_upload(old_document_filename)
    return redirect(f"/entries/{entry.id}")


@app.post("/entries/{entry_id}/delete")
def delete_entry(request: Request, session: SessionDep, entry_id: int):
    entry = repo.get_entry(session, entry_id)
    category_id = entry.category_id if entry else None
    document_filename = entry.document_filename if entry else ""
    repo.delete_entry(session, entry_id)
    remove_upload(document_filename)
    if wants_partial(request):
        return Response(status_code=200)
    return redirect(f"/categories/{category_id}" if category_id else "/")


@app.get("/search", response_class=HTMLResponse)
def search(
    request: Request,
    session: SessionDep,
    q: str = "",
    category_id: int | None = None,
    creator: str = "",
    tag: str = "",
    picker: bool = False,
):
    if picker and not q.strip() and category_id is None and not creator and not tag:
        entries = repo.recent_entries(session, limit=8)
    else:
        entries = repo.list_entries(
            session,
            category_id=category_id,
            search=q,
            creator=creator,
            tag=tag,
            sort_by="Title",
            limit=8 if picker else None,
        )
    is_partial = wants_partial(request)
    context = {
        "entries": entries,
        "query": q,
        "category_id": category_id,
        "selected_creator": creator,
        "selected_tag": tag,
        "picker": picker,
    }
    if not is_partial:
        context["categories"] = repo.list_categories(session)
        context["creators"] = repo.distinct_creators(session)
        context["tags"] = repo.distinct_tags(session)
    if is_partial and picker:
        template = "partials/search_picker.html"
    elif is_partial:
        template = "partials/search_results.html"
    else:
        template = "search.html"
    return templates.TemplateResponse(request, template, context)


def parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the Records web server.")
    default_host = os.environ.get("RECORDS_HOST", "").strip() or "127.0.0.1"
    parser.add_argument(
        "--host",
        default=default_host,
        help="Interface to bind (default: RECORDS_HOST or 127.0.0.1).",
    )
    args = parser.parse_args(argv)
    args.host = (args.host or "").strip() or "127.0.0.1"
    return args


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    args = parse_cli_args(argv)
    host = args.host
    port = 8000
    if host in WILDCARD_HOSTS:
        init_db()
        with get_session() as session:
            auth_enabled = bool(load_password_hash_cache(session))
        if not auth_enabled:
            print(
                f"WARNING: Binding to {host} with authentication disabled exposes read/write access on the LAN.",
                file=sys.stderr,
            )
    print_startup_urls(host, port)
    uvicorn.run("records.main:app", host=host, port=port, reload=False)
