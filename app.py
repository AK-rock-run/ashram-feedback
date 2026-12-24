"""Ashram feedback system. Run: python -m uvicorn app:app --port 8000"""
import csv
import html
import io
import json
import os
import re
import secrets
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Column, Integer, MetaData, String, Table, Text, create_engine, delete, select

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
# Filled in by worker.py: English versions of comments and voice messages.
translations = Table(
    "translations", meta,
    Column("response_id", String(32), primary_key=True),
    Column("field", String(40), primary_key=True),
    Column("original", Text),
    Column("english", Text),
)
jobs = Table(
    "jobs", meta,
    Column("response_id", String(32), primary_key=True),
    Column("status", String(10)),  # "done" or "error"
    Column("tries", Integer),
    Column("error", Text),
)
# Follow-up state set from the dashboard: new / progress / done.
status = Table(
    "status", meta,
    Column("response_id", String(32), primary_key=True),
    Column("state", String(12)),
)
meta.create_all(engine)


def load(name):
    return json.loads((BASE / name).read_text(encoding="utf-8"))


FORM, COURSES = load("form.json"), load("courses.json")
LANGS = ["en", "hi", "kn", "ta", "te"]
TEXT = {k: (required, label[0]) for k, _, required, label in FORM["text"] + FORM["dsy"]}
REMARKS = [f"{k}_remark" for k in FORM["ratings"]] + ["feedback", "skill_other", "program_other"]
LABELS = {f"{k}_remark": label[0] + " - comment" for k, label in FORM["ratings"].items()}
LABELS.update(feedback="Feedback", skill_other="Other skill", program_other="Other program")
CHOICES = {
    "had": FORM["issues"], "reduced": FORM["issues"], "skills": FORM["skills"],
    "programs": FORM["programs"], "willing": {"yes": FORM["q"]["willing"]},
    "donations": {k: v for _, items in FORM["donations"] for k, v in items.items()},
}
AUDIO_TYPES = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a"}
MAX_AUDIO = 5 * 1024 * 1024

app = FastAPI(title="Ashram Feedback")
(BASE / "tts").mkdir(exist_ok=True)
app.mount("/tts", StaticFiles(directory=BASE / "tts"), name="tts")  # pre-recorded read-aloud clips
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
    out["voice_lang"] = data.get("voice_lang") if data.get("voice_lang") in LANGS else ""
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
    pairs = [(label, answers[k]) for k, (_, label) in TEXT.items() if answers.get(k)]
    for k, label in FORM["ratings"].items():
        pairs.append((label[0], FORM["scale"][5 - answers[k]][0]))
        if answers.get(f"{k}_remark"):
            pairs.append((label[0] + " - comment", answers[f"{k}_remark"]))
    for k, allowed in CHOICES.items():
        if answers.get(k):
            title = FORM["q"].get(k, ["Donation"])[0]
            pairs.append((title, "; ".join(allowed[v][0] for v in answers[k])))
    for k, label in [("feedback", "Feedback"), ("skill_other", "Other skill"), ("program_other", "Other program")]:
        if answers.get(k):
            pairs.append((label, answers[k]))
    return pairs


STATES = {"new": "New", "progress": "In progress", "done": "Done"}
PUBLIC_URL = os.getenv("PUBLIC_URL", "")


def fetch(course="", state=""):
    with engine.connect() as db:
        query = select(responses).order_by(responses.c.created.desc())
        if course:
            query = query.where(responses.c.course == course)
        rows = db.execute(query).mappings().all()
        states = {s["response_id"]: s["state"] for s in db.execute(select(status)).mappings()}
        if state:
            rows = [r for r in rows if states.get(r["id"], "new") == state]
        ids = [r["id"] for r in rows]
        found = {}
        for t in db.execute(select(translations).where(translations.c.response_id.in_(ids))).mappings():
            found.setdefault(t["response_id"], {})[t["field"]] = (t["original"], t["english"])
        job_by_id = {j["response_id"]: j for j in db.execute(select(jobs).where(jobs.c.response_id.in_(ids))).mappings()}
    return rows, found, job_by_id, states


@app.post("/admin/status", dependencies=[Depends(admin)])
def set_status(id: str = Form(...), state: str = Form(...), back: str = Form("/admin")):
    if state not in STATES:
        raise HTTPException(400, "Unknown status")
    if not back.startswith("/admin"):
        back = "/admin"
    with engine.begin() as db:
        db.execute(delete(status).where(status.c.response_id == id))
        db.execute(status.insert().values(response_id=id, state=state))
    return RedirectResponse(back, status_code=303)


@app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(admin)])
def dashboard(course: str = "", state: str = ""):
    rows, found, job_by_id, states = fetch(course, state)
    e = html.escape
    parsed = [(r, json.loads(r["answers"])) for r in rows]
    back = "/admin?" + urlencode({"course": course, "state": state})

    summary = ""
    for k, label in FORM["ratings"].items():
        values = [a[k] for _, a in parsed if isinstance(a.get(k), int)]
        avg = f"{sum(values) / len(values):.1f} / 5" if values else "-"
        summary += f"<li>{e(label[0])}: <b>{avg}</b></li>"
    counts = "".join(
        f"<tr><td>{e(label[0])}</td><td>{sum(k in a.get('had', []) for _, a in parsed)}</td>"
        f"<td>{sum(k in a.get('reduced', []) for _, a in parsed)}</td></tr>"
        for k, label in FORM["issues"].items()
    )
    follow = "".join(
        f"<li>{e(a.get('name', ''))}, {e(a.get('phone', ''))}, {e(a.get('building', ''))} {e(a.get('room', ''))} ({r['created']})</li>"
        for r, a in parsed if "suicidal" in a.get("had", []) and states.get(r["id"], "new") != "done"
    )
    follow = (
        "<div class='alert'><h2>Please follow up: ticked suicidal tendency</h2>"
        f"<ul>{follow}</ul><p>Mark the response Done below once someone has been in touch.</p></div>"
    ) if follow else ""

    items = ""
    for r, a in parsed:
        st = states.get(r["id"], "new")
        details = "".join(f"<tr><th>{e(k)}</th><td>{e(str(v))}</td></tr>" for k, v in english(a))
        if r["audio"] and a.get("voice_lang"):
            details += f"<tr><th>Voice language</th><td>{e(a['voice_lang'])}</td></tr>"
        review = ""
        for key, (original, eng) in found.get(r["id"], {}).items():
            if key == "_review":
                review = eng
            elif key == "voice":
                details += f"<tr><th>Voice message - transcript</th><td>{e(original)}</td></tr>"
            if key != "_review" and original != eng:
                name = "Voice message" if key == "voice" else LABELS[key]
                details += f"<tr class='en'><th>{e(name)} (English)</th><td>{e(eng)}</td></tr>"
        job = job_by_id.get(r["id"])
        needs = r["audio"] or (r["lang"] != "en" and any(a.get(k) for k in REMARKS))
        note = ""
        if review:
            note += f"<p class='warn'>Needs review - listen to the audio: {e(review)}</p>"
        if job and job["status"] == "error":
            note += f"<p class='warn'>Translation failed (attempt {job['tries']}): {e(job['error'] or '')}</p>"
        elif not job and needs:
            note += "<p class='warn'>Translation pending</p>"
        player = f"<audio controls src='/admin/audio/{e(r['audio'])}'></audio>" if r["audio"] else ""
        options = "".join(f"<option value='{k}'{' selected' if k == st else ''}>{v}</option>" for k, v in STATES.items())
        form = (
            f"<form method='post' action='/admin/status'><input type='hidden' name='id' value='{r['id']}'>"
            f"<input type='hidden' name='back' value='{e(back)}'>Status: <select name='state'>{options}</select> <button>Save</button></form>"
        )
        flag = " | <b class='warn'>Review</b>" if review else ""
        items += (
            f"<details><summary>{r['created']} | {e(a.get('name', ''))} | {e(r['course'])} | {r['lang']} | "
            f"{STATES[st]}{flag}</summary>{note}{form}<table>{details}</table>{player}</details>"
        )

    course_opts = "".join(f"<option{' selected' if c == course else ''}>{e(c)}</option>" for c in COURSES)
    state_opts = "".join(f"<option value='{k}'{' selected' if k == state else ''}>{v}</option>" for k, v in STATES.items())
    export = "/admin/export.csv?" + urlencode({"course": course, "state": state})
    return (
        "<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        "<title>Feedback dashboard</title><style>body{font-family:sans-serif;margin:16px auto;max-width:800px;padding:0 16px}"
        "td,th{border:1px solid #ccc;padding:6px;text-align:left;vertical-align:top}table{border-collapse:collapse;margin:8px 0}"
        "summary{padding:8px;border-bottom:1px solid #ddd;cursor:pointer}.alert{border:2px solid #b91c1c;padding:0 16px}"
        ".warn{color:#b45309}.en td{background:#ecfdf5}</style>"
        f"<h1>Feedback dashboard</h1><form><select name='course'><option value=''>All courses</option>{course_opts}</select> "
        f"<select name='state'><option value=''>Any status</option>{state_opts}</select> <button>Show</button></form>"
        f"<p>{len(rows)} responses | <a href='{e(export)}'>Download for Excel (CSV)</a> | <a href='/admin/qr'>QR codes to print</a></p>"
        f"{follow}<ul>{summary}</ul>"
        f"<table><tr><th>Program experience</th><th>Had before</th><th>Reduced</th></tr>{counts}</table>"
        f"<h2>Responses</h2>{items}"
    )


def cell(value):
    """Stop spreadsheet programs from running text that starts like a formula."""
    s = str(value)
    if s and (s[0] in "=@\t\r" or (s[0] in "+-" and not re.fullmatch(r"[+-][\d\s()-]*", s))):
        return "'" + s
    return s


@app.get("/admin/export.csv", dependencies=[Depends(admin)])
def export(course: str = "", state: str = ""):
    rows, found, _, states = fetch(course, state)
    out = io.StringIO()
    writer = csv.writer(out)
    names = lambda key, a, allowed: "; ".join(allowed[v][0] for v in a.get(key, []) if v in allowed)
    header = (
        ["Time", "Course", "Form language", "Voice language", "Status"]
        + [label for _, label in TEXT.values()]
        + [x for label in FORM["ratings"].values() for x in (label[0], label[0] + " - comment")]
        + ["Previously had", "Program helped reduce", "Seva", "Skills", "Other skill", "Programs wanted",
           "Other program", "Donations", "Feedback", "Feedback (English)", "Voice transcript",
           "Voice message (English)", "Needs review"]
    )
    writer.writerow(header)
    for r in rows:
        a, f = json.loads(r["answers"]), found.get(r["id"], {})
        english_of = lambda key: f[key][1] if key in f else a.get(key, "")
        line = [r["created"], r["course"], r["lang"], a.get("voice_lang", ""), STATES[states.get(r["id"], "new")]]
        line += [a.get(k, "") for k in TEXT]
        for k in FORM["ratings"]:
            line += [FORM["scale"][5 - a[k]][0] if isinstance(a.get(k), int) else "", english_of(f"{k}_remark")]
        line += [
            names("had", a, FORM["issues"]), names("reduced", a, FORM["issues"]),
            "Yes" if a.get("willing") else "", names("skills", a, FORM["skills"]), a.get("skill_other", ""),
            names("programs", a, FORM["programs"]), a.get("program_other", ""), names("donations", a, CHOICES["donations"]),
            a.get("feedback", ""), english_of("feedback"),
            f["voice"][0] if "voice" in f else "", f["voice"][1] if "voice" in f else "",
            f["_review"][1] if "_review" in f else "",
        ]
        writer.writerow([cell(x) for x in line])
    return Response(
        out.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=feedback.csv"},
    )


@app.get("/admin/qr", response_class=HTMLResponse, dependencies=[Depends(admin)])
def qr_page(request: Request):
    import segno

    base = (PUBLIC_URL or str(request.base_url)).rstrip("/") + "/"
    e = html.escape
    cards = ""
    for name, url in [("All courses", base)] + [(c, f"{base}?course={quote(c)}") for c in COURSES]:
        svg = segno.make(url, error="m").svg_inline(scale=5, border=2)
        cards += f"<div class='c'>{svg}<h3>{e(name)}</h3><small>{e(url)}</small></div>"
    return (
        "<!doctype html><meta charset='utf-8'><title>QR codes</title><style>body{font-family:sans-serif;margin:16px}"
        ".g{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px}"
        ".c{border:1px solid #ccc;padding:12px;text-align:center;break-inside:avoid}.c svg{width:200px;height:200px}"
        "@media print{button,p{display:none}}</style><h1>QR codes</h1>"
        "<p>Print and display. Each course code opens the form with that course already selected. "
        "If the web address shown is wrong, set PUBLIC_URL on the server.</p>"
        f"<button onclick='print()'>Print</button><div class='g'>{cards}</div>"
    )
