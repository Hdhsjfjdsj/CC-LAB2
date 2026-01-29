from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from database import get_db
from checkout import checkout_logic
import time
import threading

app = FastAPI()
SRN = "PES1UG2XCSXXX"
templates = Jinja2Templates(directory="templates")

# Simple in-memory cache for events to reduce DB hits under load.
# Uses a short TTL so changes propagate quickly while avoiding frequent disk IO.
_events_cache = None
_events_cache_time = 0.0
_EVENTS_CACHE_TTL = 2.0  # seconds
_events_cache_lock = threading.Lock()

# Per-user cache for my-events to reduce DB queries when load hits the same user
_MY_EVENTS_CACHE = {}
_MY_EVENTS_CACHE_TIME = {}
_MY_EVENTS_CACHE_TTL = 2.0  # seconds
_my_events_cache_lock = threading.Lock()

def _fetch_events_from_db():
    db = get_db()
    rows = db.execute("SELECT * FROM events").fetchall()
    # Convert sqlite Row objects to plain dicts for safe reuse across requests
    return [dict(r) for r in rows]


def _fetch_my_events_from_db(user: str):
    db = get_db()
    rows = db.execute(
        """
        SELECT events.name, events.fee
        FROM events
        JOIN registrations ON events.id = registrations.event_id
        WHERE registrations.username=?
        """,
        (user,)
    ).fetchall()
    return [dict(r) for r in rows]


@app.on_event("startup")
def startup():
    db = get_db()
    db.execute("CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, password TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, fee INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS registrations (username TEXT, event_id INTEGER)")
    db.commit()


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    return templates.TemplateResponse("register.html", {"request": request})


@app.post("/register")
def register(username: str = Form(...), password: str = Form(...)):
    db = get_db()
    try:
        db.execute("INSERT INTO users VALUES (?,?)", (username, password))
        db.commit()
    except:
        return HTMLResponse("Username already exists. Try a different one.")
    return RedirectResponse("/login", status_code=302)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse("login.html", {"request": request})


@app.post("/login", response_class=HTMLResponse)
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE username=? AND password=?",
        (username, password)
    ).fetchone()

    if not user:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "❌ Invalid username or password", "user": ""}
        )

    return RedirectResponse(f"/events?user={username}", status_code=302)



@app.get("/events", response_class=HTMLResponse)
def events(request: Request, user: str):
    global _events_cache, _events_cache_time

    now = time.monotonic()
    # Fast path: serve from cache when fresh
    if _events_cache is not None and (now - _events_cache_time) < _EVENTS_CACHE_TTL:
        rows = _events_cache
    else:
        # Lock while refreshing to avoid stampede under heavy load
        with _events_cache_lock:
            now = time.monotonic()
            if _events_cache is not None and (now - _events_cache_time) < _EVENTS_CACHE_TTL:
                rows = _events_cache
            else:
                rows = _fetch_events_from_db()
                _events_cache = rows
                _events_cache_time = now

    return templates.TemplateResponse(
        "events.html",
        {"request": request, "events": rows, "user": user}
    )


@app.get("/register_event/{event_id}")
def register_event(event_id: int, user: str):
    if event_id == 404:
        1 / 0

    db = get_db()
    db.execute("INSERT INTO registrations VALUES (?,?)", (user, event_id))
    db.commit()

    return RedirectResponse(f"/my-events?user={user}", status_code=302)


@app.get("/my-events", response_class=HTMLResponse)
def my_events(request: Request, user: str):
    global _MY_EVENTS_CACHE, _MY_EVENTS_CACHE_TIME

    now = time.monotonic()
    cached = _MY_EVENTS_CACHE.get(user)
    cached_time = _MY_EVENTS_CACHE_TIME.get(user, 0.0)

    if cached is not None and (now - cached_time) < _MY_EVENTS_CACHE_TTL:
        rows = cached
    else:
        with _my_events_cache_lock:
            now = time.monotonic()
            cached = _MY_EVENTS_CACHE.get(user)
            cached_time = _MY_EVENTS_CACHE_TIME.get(user, 0.0)
            if cached is not None and (now - cached_time) < _MY_EVENTS_CACHE_TTL:
                rows = cached
            else:
                rows = _fetch_my_events_from_db(user)
                _MY_EVENTS_CACHE[user] = rows
                _MY_EVENTS_CACHE_TIME[user] = now

    return templates.TemplateResponse(
        "my_events.html",
        {"request": request, "events": rows, "user": user}
    )


@app.get("/checkout", response_class=HTMLResponse)
def checkout(request: Request):
    total = checkout_logic()
    return templates.TemplateResponse(
        "checkout.html",
        {"request": request, "total": total, "user": ""}
    )
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    # Try to keep user on UI even when it crashes
    user = request.query_params.get("user", "")

    return templates.TemplateResponse(
        "error.html",
        {
            "request": request,
            "status_code": 500,
            "detail": str(exc),
            "user": user
        },
        status_code=500
    )