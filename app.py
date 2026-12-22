"""Ashram feedback system. Run: python -m uvicorn app:app --port 8000"""
import html
import json
import os
import secrets
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy import Column, MetaData, String, Table, Text, create_engine, select

BASE = Path(__file__).parent
DATA = Path(os.getenv("DATA_DIR", BASE / "data"))
AUDIO = DATA / "audio"
AUDIO.mkdir(parents=True, exist_ok=True)

engine = create_engine(os.getenv("DATABASE_URL", f"sqlite:///{DATA / 'feedback.db'}"))
meta = MetaData()
responses = Table(
    "responses", meta,
    Column("id", String(32), primary_key=True),
    Column("created", String(19)),
    Column("course", String(100)),
    Column("lang", String(5)),
    Column("answers", Text),
    Column("audio", String(60)),
)
meta.create_all(engine)


def load(name):
    return json.loads((BASE / name).read_text(encoding="utf-8"))


FORM, COURSES = load("form.json"), load("courses.json")
LANGS = ["en", "hi", "kn", "ta", "te"]
TEXT = {k: (required, label[0]) for k, _, required, label in FORM["text"] + FORM["dsy"]}
REMARKS = [f"{k}_remark" for k in FORM["ratings"]] + ["feedback", "skill_other", "program_other"]
CHOICES = {
    "had": FORM["issues"], "reduced": FORM["issues"], "skills": FORM["skills"],
    "programs": FORM["programs"], "willing": {"yes": FORM["q"]["willing"]},
    "donations": {k: v for _, items in FORM["donations"] for k, v in items.items()},
}
AUDIO_TYPES = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a"}
MAX_AUDIO = 5 * 1024 * 1024

app = FastAPI(title="Ashram Feedback")
security = HTTPBasic()


@app.get("/")
def home():
    return FileResponse(BASE / "index.html")


@app.get("/api/form")
def form_definition():
    return {**FORM, "courses": COURSES}


def clean(raw):
    """Keep only known fields, with length limits. Raises ValueError if invalid."""
    data = json.loads(raw)
    out = {k: str(data.get(k, "")).strip()[:100] for k in TEXT}
    if any(required and not out[k] for k, (required, _) in TEXT.items()):
        raise ValueError("missing field")
    out.update({k: str(data.get(k, "")).strip()[:2000] for k in REMARKS})
    for k in FORM["ratings"]:
        out[k] = data[k]
        if type(out[k]) is not int or not 1 <= out[k] <= 5:
            raise ValueError("bad rating")
    for k, allowed in CHOICES.items():
        picked = data.get(k, [])
        if not set(picked) <= set(allowed):
            raise ValueError("bad choice")
        out[k] = picked
    return out


@app.post("/api/feedback")
async def submit(
    course: str = Form(...),
    lang: str = Form(...),
    answers: str = Form(...),
    audio: UploadFile | None = File(None),
):
    try:
        if course not in COURSES or lang not in LANGS:
            raise ValueError("bad course or language")
        values = clean(answers)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(400, "Invalid form data")

    audio_name = ""
    if audio is not None:
        ext = AUDIO_TYPES.get((audio.content_type or "").split(";")[0])
        blob = await audio.read(MAX_AUDIO + 1)
        if not ext or len(blob) > MAX_AUDIO:
            raise HTTPException(400, "Unsupported or too large audio")
        audio_name = uuid.uuid4().hex + ext
        (AUDIO / audio_name).write_bytes(blob)

    with engine.begin() as db:
        db.execute(responses.insert().values(
            id=uuid.uuid4().hex,
            created=datetime.now().isoformat(sep=" ", timespec="seconds"),
            course=course, lang=lang, audio=audio_name,
            answers=json.dumps(values, ensure_ascii=False),
        ))
    return {"ok": True}


def admin(cred: HTTPBasicCredentials = Depends(security)):
    password = os.getenv("ADMIN_PASSWORD")
    if not password or not secrets.compare_digest(cred.password.encode(), password.encode()):
        raise HTTPException(401, "Wrong password", headers={"WWW-Authenticate": "Basic"})


@app.get("/admin/audio/{name}", dependencies=[Depends(admin)])
def get_audio(name: str):
    path = AUDIO / Path(name).name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


def english(answers):
    """(label, value) pairs for every filled answer."""
    pairs = [(label, answers[k]) for k, (_, label) in TEXT.items() if answers[k]]
    for k, label in FORM["ratings"].items():
        pairs.append((label[0], FORM["scale"][5 - answers[k]][0]))
        if answers[f"{k}_remark"]:
            pairs.append((label[0] + " - comment", answers[f"{k}_remark"]))
    for k, allowed in CHOICES.items():
        if answers[k]:
            title = FORM["q"].get(k, ["Donation"])[0]
            pairs.append((title, "; ".join(allowed[v][0] for v in answers[k])))
    for k, label in [("feedback", "Feedback"), ("skill_other", "Other skill"), ("program_other", "Other program")]:
        if answers[k]:
            pairs.append((label, answers[k]))
    return pairs


@app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(admin)])
def dashboard(course: str = ""):
    with engine.connect() as db:
        query = select(responses).order_by(responses.c.created.desc())
        if course:
            query = query.where(responses.c.course == course)
        rows = db.execute(query).mappings().all()

    e = html.escape
    parsed = [(r, json.loads(r["answers"])) for r in rows]
    summary = ""
    for k, label in FORM["ratings"].items():
        values = [a[k] for _, a in parsed]
        avg = f"{sum(values) / len(values):.1f} / 5" if values else "-"
        summary += f"<li>{e(label[0])}: <b>{avg}</b></li>"
    counts = "".join(
        f"<tr><td>{e(label[0])}</td><td>{sum(k in a['had'] for _, a in parsed)}</td>"
        f"<td>{sum(k in a['reduced'] for _, a in parsed)}</td></tr>"
        for k, label in FORM["issues"].items()
    )
    follow = "".join(
        f"<li>{e(a['name'])}, {e(a['phone'])}, {e(a['building'])} {e(a['room'])} ({r['created']})</li>"
        for r, a in parsed if "suicidal" in a["had"]
    )
    follow = f"<div class='alert'><h2>Please follow up: ticked suicidal tendency</h2><ul>{follow}</ul></div>" if follow else ""

    items = ""
    for r, a in parsed:
        details = "".join(f"<tr><th>{e(k)}</th><td>{e(str(v))}</td></tr>" for k, v in english(a))
        player = f"<audio controls src='/admin/audio/{e(r['audio'])}'></audio>" if r["audio"] else ""
        items += (
            f"<details><summary>{r['created']} | {e(a['name'])} | {e(r['course'])} | {r['lang']}</summary>"
            f"<table>{details}</table>{player}</details>"
        )
    options = "".join(f"<option{' selected' if c == course else ''}>{e(c)}</option>" for c in COURSES)

    return (
        "<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        "<title>Feedback dashboard</title><style>body{font-family:sans-serif;margin:16px auto;max-width:800px;padding:0 16px}"
        "td,th{border:1px solid #ccc;padding:6px;text-align:left;vertical-align:top}table{border-collapse:collapse;margin:8px 0}"
        "summary{padding:8px;border-bottom:1px solid #ddd;cursor:pointer}.alert{border:2px solid #b91c1c;padding:0 16px}</style>"
        f"<h1>Feedback dashboard</h1><form><select name='course'><option value=''>All courses</option>{options}</select> "
        f"<button>Show</button></form><p>{len(rows)} responses</p>{follow}<ul>{summary}</ul>"
        f"<table><tr><th>Program experience</th><th>Had before</th><th>Reduced</th></tr>{counts}</table>"
        f"<h2>Responses</h2>{items}"
    )
