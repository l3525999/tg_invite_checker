import asyncio
import csv
import hmac
import io
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from telethon import TelegramClient, errors, functions, types

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
DB = DATA / "results.sqlite3"
HTML = ROOT / "index.html"
APP_USER = os.getenv("APP_USERNAME", "")
APP_PASSWORD = os.getenv("APP_PASSWORD", "")
API_ID = int(os.getenv("TELEGRAM_API_ID", "0") or "0")
API_HASH = os.getenv("TELEGRAM_API_HASH", "")
DELAY = max(1.0, float(os.getenv("CHECK_DELAY_SECONDS", "1.5")))
security = HTTPBasic()
app = FastAPI(title="Telegram Invite Checker")
tg = None
auth_lock = asyncio.Lock()
job_lock = asyncio.Lock()
running_tasks = {}
pending_phone = ""
pending_hash = ""

def protect(creds: HTTPBasicCredentials = Depends(security)):
    if not APP_USER or not APP_PASSWORD:
        raise HTTPException(503, "Configure APP_USERNAME and APP_PASSWORD in Render")
    if not (hmac.compare_digest(creds.username, APP_USER) and
            hmac.compare_digest(creds.password, APP_PASSWORD)):
        raise HTTPException(401, "Wrong login", headers={"WWW-Authenticate": "Basic"})
    return True

def connect_db():
    connection = sqlite3.connect(DB)
    connection.row_factory = sqlite3.Row
    return connection

def setup_db():
    with connect_db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, total INTEGER, done INTEGER,
            status TEXT, error TEXT, created TEXT)""")
        c.execute("""CREATE TABLE IF NOT EXISTS results (
            id INTEGER PRIMARY KEY AUTOINCREMENT, job TEXT,
            url TEXT, invite TEXT, status TEXT, title TEXT,
            description TEXT, details TEXT)""")

setup_db()

async def client():
    global tg
    if not API_ID or not API_HASH:
        raise HTTPException(503, "Set TELEGRAM_API_ID and TELEGRAM_API_HASH in Render")
    if tg is None:
        tg = TelegramClient(str(DATA / "telegram"), API_ID, API_HASH)
    if not tg.is_connected():
        await tg.connect()
    return tg

def parse_invite(raw):
    s = raw.strip()
    if not s:
        return None
    if not re.match(r"^https?://", s, re.I):
        s = "https://" + s
    try:
        p = urlparse(s)
        if p.hostname not in ("t.me", "www.t.me", "telegram.me", "www.telegram.me"):
            return None
        path = p.path.strip("/")
        if path.startswith("+"):
            value = path[1:]
        elif path.startswith("joinchat/"):
            value = path[len("joinchat/"):]
        else:
            return None
        return value if re.fullmatch(r"[a-zA-Z0-9_-]{5,}", value) else None
    except Exception:
        return None

@app.get("/")
async def home(_=Depends(protect)):
    return FileResponse(HTML, media_type="text/html")

@app.get("/api/auth")
async def auth_status(_=Depends(protect)):
    c = await client()
    return {"authorized": await c.is_user_authorized(), "configured": True}

@app.post("/api/send-code")
async def send_code(payload: dict, _=Depends(protect)):
    global pending_phone, pending_hash
    phone = str(payload.get("phone", "")).strip()
    if not phone or len(phone) > 30:
        raise HTTPException(400, "Введите номер в международном формате")
    async with auth_lock:
        c = await client()
        if await c.is_user_authorized():
            return {"authorized": True}
        try:
            sent = await c.send_code_request(phone)
        except errors.RPCError as e:
            raise HTTPException(400, str(e))
        pending_phone, pending_hash = phone, sent.phone_code_hash
        return {"sent": True}

@app.post("/api/sign-in")
async def sign_in(payload: dict, _=Depends(protect)):
    async with auth_lock:
        c = await client()
        if not pending_phone or not pending_hash:
            raise HTTPException(400, "Сначала запросите код")
        try:
            await c.sign_in(phone=pending_phone, code=str(payload.get("code", "")).strip(),
                            phone_code_hash=pending_hash)
            return {"authorized": True}
        except errors.SessionPasswordNeededError:
            return {"password_needed": True}
        except errors.RPCError as e:
            raise HTTPException(400, str(e))

@app.post("/api/password")
async def sign_in_password(payload: dict, _=Depends(protect)):
    async with auth_lock:
        c = await client()
        try:
            await c.sign_in(password=str(payload.get("password", "")))
        except errors.RPCError as e:
            raise HTTPException(400, str(e))
        return {"authorized": await c.is_user_authorized()}

async def check_hash(hash_value):
    c = await client()
    try:
        v = await c(functions.messages.CheckChatInviteRequest(hash=hash_value))
        if isinstance(v, types.ChatInviteAlready):
            return ("УЖЕ В ЧАТЕ", getattr(v.chat, "title", "") or "",
                    getattr(v.chat, "about", "") or "",
                    "Аккаунт уже состоит в чате; актуальность этого приглашения не подтверждена.")
        title = getattr(v, "title", "") or ""
        description = getattr(v, "about", "") or ""
        status = "ТРЕБУЕТСЯ ЗАЯВКА" if getattr(v, "request_needed", False) else "АКТИВНА"
        return (status, title, description, "Telegram распознал приглашение")
    except errors.InviteHashExpiredError:
        return ("ИСТЕКЛА", "", "", "Истекло или отозвано")
    except errors.InviteHashInvalidError:
        return ("НЕДЕЙСТВИТЕЛЬНА", "", "", "Telegram не распознал ссылку")
    except errors.FloodWaitError as e:
        return ("FLOOD_WAIT", "", "", str(e.seconds))
    except errors.RPCError as e:
        return ("ОШИБКА TELEGRAM", "", "", type(e).__name__)
    except Exception as e:
        return ("ОШИБКА", "", "", type(e).__name__)

async def run_job(job_id, entries):
    try:
        with connect_db() as c:
            c.execute("UPDATE jobs SET status='В ПРОЦЕССЕ' WHERE id=?", (job_id,))
        for original, hash_value in entries:
            if not hash_value:
                status, title, description, details = "НЕ ССЫЛКА", "", "", "Не поддерживаемый формат"
            else:
                status, title, description, details = await check_hash(hash_value)
                if status == "FLOOD_WAIT":
                    seconds = int(details)
                    if seconds > 900:
                        with connect_db() as c:
                            c.execute("UPDATE jobs SET status='ОСТАНОВЛЕН', error=? WHERE id=?",
                                      (f"Telegram требует паузу {seconds} с. Продолжите проверку позже.", job_id))
                        return
                    await asyncio.sleep(seconds + 2)
                    status, title, description, details = await check_hash(hash_value)
                    if status == "FLOOD_WAIT":
                        with connect_db() as c:
                            c.execute("UPDATE jobs SET status='ОСТАНОВЛЕН', error=? WHERE id=?",
                                      (f"Telegram требует паузу {details} с.", job_id))
                        return
                await asyncio.sleep(DELAY)
            with connect_db() as c:
                c.execute("""INSERT INTO results (job,url,invite,status,title,description,details)
                             VALUES (?,?,?,?,?,?,?)""",
                          (job_id, original, hash_value or "", status, title, description, details))
                c.execute("UPDATE jobs SET done=done+1 WHERE id=?", (job_id,))
        with connect_db() as c:
            c.execute("UPDATE jobs SET status='ГОТОВО' WHERE id=?", (job_id,))
    except Exception as e:
        with connect_db() as c:
            c.execute("UPDATE jobs SET status='ОШИБКА', error=? WHERE id=?",
                      (type(e).__name__ + ": " + str(e)[:200], job_id))
    finally:
        running_tasks.pop(job_id, None)

@app.post("/api/upload")
async def upload(file: UploadFile = File(...), _=Depends(protect)):
    c = await client()
    if not await c.is_user_authorized():
        raise HTTPException(401, "Сначала войдите в Telegram")
    if any(not task.done() for task in running_tasks.values()):
        raise HTTPException(409, "Другая проверка уже выполняется")
    raw = await file.read(2_000_001)
    if len(raw) > 2_000_000:
        raise HTTPException(413, "Максимальный размер файла: 2 МБ")
    try:
        lines = raw.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise HTTPException(400, "TXT должен быть в UTF-8")
    entries, seen = [], set()
    for line in lines:
        url = line.strip()
        if not url or url.startswith("#") or url in seen:
            continue
        seen.add(url)
        entries.append((url, parse_invite(url)))
    if not entries:
        raise HTTPException(400, "В файле нет ссылок")
    if len(entries) > 10000:
        raise HTTPException(400, "Максимум 10 000 уникальных строк")
    job_id = uuid.uuid4().hex
    with connect_db() as db:
        db.execute("""INSERT INTO jobs (id,total,done,status,error,created)
                      VALUES (?,?,0,'В ОЧЕРЕДИ','',?)""",
                   (job_id, len(entries), datetime.now(timezone.utc).isoformat()))
    running_tasks[job_id] = asyncio.create_task(run_job(job_id, entries))
    return {"job_id": job_id, "total": len(entries)}

@app.get("/api/job/{job_id}")
async def job(job_id: str, _=Depends(protect)):
    with connect_db() as c:
        job_row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job_row:
            raise HTTPException(404, "Задание не найдено")
        items = [dict(x) for x in c.execute(
            "SELECT url,status,title,description,details FROM results WHERE job=? ORDER BY id DESC LIMIT 50",
            (job_id,)).fetchall()]
    return {"job": dict(job_row), "items": items}

@app.get("/api/export/{job_id}")
async def export(job_id: str, _=Depends(protect)):
    with connect_db() as c:
        exists = c.execute("SELECT id FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not exists:
            raise HTTPException(404, "Задание не найдено")
        rows = c.execute("""SELECT url,status,title,description,details FROM results
                            WHERE job=? ORDER BY id""", (job_id,)).fetchall()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["URL", "Статус", "Название", "Описание", "Примечание"])
    for row in rows:
        writer.writerow(["'" + str(value) if str(value).startswith(("=", "+", "-", "@")) else value
                         for value in row])
    data = ("\ufeff" + output.getvalue()).encode("utf-8")
    return StreamingResponse(io.BytesIO(data), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename=results-{job_id}.csv"})
