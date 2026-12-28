"""Ashram feedback system. Run: python -m uvicorn app:app --port 8000"""
import csv
import html
import io
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta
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


FORM = load("form.json")
COURSE_GROUPS = load("courses.json")  # [{"group": "...", "items": ["course", ...]}, ...]
COURSES = [c for g in COURSE_GROUPS for c in g["items"]]
COURSE_GROUP = {c: g["group"] for g in COURSE_GROUPS for c in g["items"]}
BUILDINGS = load("buildings.json")
BUILDING_BY_KEY = {b.casefold(): b for b in BUILDINGS}
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]{2,}")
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
(BASE / "static").mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")  # logo
security = HTTPBasic()


@app.get("/")
def home():
    return FileResponse(BASE / "index.html")


@app.get("/api/form")
def form_definition():
    return {**FORM, "courses": COURSES, "course_groups": COURSE_GROUPS, "buildings": BUILDINGS}


def clean(raw):
    """Keep only known fields, with length limits. Raises ValueError if invalid."""
    data = json.loads(raw)
    out = {k: str(data.get(k, "")).strip()[:100] for k in TEXT}
    if any(required and not out[k] for k, (required, _) in TEXT.items()):
        raise ValueError("missing field")
    if len(out["name"]) < 2:
        raise ValueError("name too short")
    digits = re.sub(r"\D", "", out["phone"])
    if not re.fullmatch(r"[0-9+\-\s()]+", out["phone"]) or not 7 <= len(digits) <= 15:
        raise ValueError("bad phone number")
    if not EMAIL.fullmatch(out["email"]):
        raise ValueError("bad e-mail")
    if out["building"].casefold() not in BUILDING_BY_KEY:
        raise ValueError("building not in list")
    out["building"] = BUILDING_BY_KEY[out["building"].casefold()]
    if out.get("dsy_amount") and not (re.fullmatch(r"\d+(\.\d+)?", out["dsy_amount"]) and float(out["dsy_amount"]) > 0):
        raise ValueError("bad amount")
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
RKEYS = list(FORM["ratings"])
SHORT = {k: v[0].replace("Overall ", "").replace(" Experience", "") for k, v in FORM["ratings"].items()}
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]  # validated categorical slots 1-4 (light surface)
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def bname(a):
    return re.sub(r"\s+", " ", a.get("building", "")).strip()


def low_rated(a):
    return any(isinstance(a.get(k), int) and a[k] <= 2 for k in RKEYS)


def mean(values):
    values = [v for v in values if isinstance(v, (int, float))]
    return sum(values) / len(values) if values else None


def filters_from(course="", state="", building="", start="", end="", low=""):
    return {
        "course": course if course in COURSES else "", "state": state if state in STATES else "",
        "building": building[:100], "start": start if DATE.fullmatch(start) else "",
        "end": end if DATE.fullmatch(end) else "", "low": "1" if low else "",
    }


def fetch(f):
    with engine.connect() as db:
        query = select(responses).order_by(responses.c.created.desc())
        if f["course"]:
            query = query.where(responses.c.course == f["course"])
        if f["start"]:
            query = query.where(responses.c.created >= f["start"])
        if f["end"]:
            query = query.where(responses.c.created <= f["end"] + " 23:59:59")
        rows = list(db.execute(query).mappings().all())
        states = {s["response_id"]: s["state"] for s in db.execute(select(status)).mappings()}
        if f["state"]:
            rows = [r for r in rows if states.get(r["id"], "new") == f["state"]]
        if f["building"]:
            want = f["building"].casefold()
            rows = [r for r in rows if bname(json.loads(r["answers"])).casefold() == want]
        if f["low"]:
            rows = [r for r in rows if low_rated(json.loads(r["answers"]))]
        ids = [r["id"] for r in rows]
        found = {}
        for t in db.execute(select(translations).where(translations.c.response_id.in_(ids))).mappings():
            found.setdefault(t["response_id"], {})[t["field"]] = (t["original"], t["english"])
        job_by_id = {j["response_id"]: j for j in db.execute(select(jobs).where(jobs.c.response_id.in_(ids))).mappings()}
    return rows, found, job_by_id, states


def all_buildings():
    """The full accommodation list (buildings.json), each with how many responses it has."""
    with engine.connect() as db:
        counts = {}
        for (raw,) in db.execute(select(responses.c.answers)):
            key = bname(json.loads(raw)).casefold()
            counts[key] = counts.get(key, 0) + 1
    rows = [[name, counts.pop(name.casefold(), 0)] for name in BUILDINGS]
    rows += [[name, n] for name, n in counts.items() if name]  # older entries typed by hand
    return sorted(rows, key=lambda x: (-x[1], x[0].casefold()))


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


def bucket_mode(rows):
    days = sorted({r["created"][:10] for r in rows})
    if len(days) < 2:
        return None
    span = (datetime.fromisoformat(days[-1]) - datetime.fromisoformat(days[0])).days
    return "day" if span <= 14 else "week" if span <= 200 else "month"


def bucket_key(created, mode):
    d = datetime.strptime(created[:10], "%Y-%m-%d")
    if mode == "week":
        d -= timedelta(days=d.weekday())
    return d.strftime("%Y-%m") if mode == "month" else d.strftime("%Y-%m-%d")


def bucket_label(key, mode):
    d = datetime.strptime(key if mode != "month" else key + "-01", "%Y-%m-%d")
    return d.strftime("%b %Y") if mode == "month" else (("Wk " if mode == "week" else "") + d.strftime("%d %b"))


def line_chart(labels, series):
    """series: list of (name, color, values-with-None). One y axis, 1 to 5."""
    W, H, L, R, T, B = 760, 280, 34, 165, 14, 36
    n = len(labels)
    x = lambda i: L + (i * (W - L - R) / (n - 1) if n > 1 else 0)
    y = lambda v: T + (5 - v) / 4 * (H - T - B)
    out = [f"<svg class='lc' viewBox='0 0 {W} {H}' role='img' aria-label='Average ratings over time'>"]
    for v in range(1, 6):
        out.append(f"<line x1='{L}' x2='{W - R}' y1='{y(v):.1f}' y2='{y(v):.1f}' class='grid'/>"
                   f"<text x='{L - 8}' y='{y(v) + 4:.1f}' text-anchor='end' class='ax'>{v}</text>")
    step = max(1, -(-n // 8))
    for i in range(0, n, step):
        out.append(f"<text x='{x(i):.1f}' y='{H - 12}' text-anchor='middle' class='ax'>{html.escape(labels[i])}</text>")
    ends = []
    for name, color, vals in series:
        path, pen = "", False
        for i, v in enumerate(vals):
            if v is None:
                pen = False
                continue
            path += f"{'L' if pen else 'M'}{x(i):.1f},{y(v):.1f} "
            pen = True
        out.append(f"<path d='{path}' fill='none' stroke='{color}' stroke-width='2' stroke-linejoin='round'/>")
        for i, v in enumerate(vals):
            if v is not None:
                out.append(f"<circle cx='{x(i):.1f}' cy='{y(v):.1f}' r='4' fill='{color}' stroke='#fff' stroke-width='2'/>")
        last = [i for i, v in enumerate(vals) if v is not None]
        if last:
            ends.append([y(vals[last[-1]]), name, color])
    ends.sort()
    for i in range(1, len(ends)):  # keep end labels apart
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 15)
    for ypos, name, color in ends:
        out.append(f"<rect x='{W - R + 8}' y='{ypos - 5:.1f}' width='8' height='8' rx='2' fill='{color}'/>"
                   f"<text x='{W - R + 21}' y='{ypos + 4:.1f}' class='lab'>{html.escape(name)}</text>")
    tips = []
    for i in range(n):
        rows = "".join(f"<br>{html.escape(nm)}: <b>{v[i]:.1f}</b>" for nm, _, v in series if v[i] is not None)
        tips.append(f"<b>{html.escape(labels[i])}</b>{rows}")
    out.append("<line class='cross' y1='%d' y2='%d' style='display:none'/>" % (T, H - B))
    for i in range(n):
        lo = x(i) - ((x(i) - x(i - 1)) / 2 if i else 0) if n > 1 else L
        hi = x(i) + ((x(i + 1) - x(i)) / 2 if i < n - 1 else 0) if n > 1 else W - R
        out.append(f"<rect class='hit' data-i='{i}' data-x='{x(i):.1f}' x='{lo:.1f}' y='{T}' width='{max(hi - lo, 8):.1f}' height='{H - T - B}'/>")
    out[0] = out[0][:-1] + f" data-tips='{html.escape(json.dumps(tips), quote=True)}'>"
    return "".join(out) + "</svg>"


def bar_chart(labels, counts):
    W, H, T, B = 760, 170, 22, 30
    n = len(labels)
    slot = (W - 20) / n
    w = min(48, slot * 0.7)
    top = max(counts) or 1
    out = [f"<svg class='bc' viewBox='0 0 {W} {H}' role='img' aria-label='Responses over time'>",
           f"<line x1='10' x2='{W - 10}' y1='{H - B}' y2='{H - B}' class='grid'/>"]
    step = max(1, -(-n // 10))
    for i, (lab, c) in enumerate(zip(labels, counts)):
        cx = 10 + slot * (i + 0.5)
        h = (H - B - T) * c / top
        base, yy, r = H - B, H - B - h, min(4, h)
        out.append(f"<path d='M{cx - w / 2:.1f},{base} L{cx - w / 2:.1f},{yy + r:.1f} Q{cx - w / 2:.1f},{yy:.1f} {cx - w / 2 + r:.1f},{yy:.1f} "
                   f"L{cx + w / 2 - r:.1f},{yy:.1f} Q{cx + w / 2:.1f},{yy:.1f} {cx + w / 2:.1f},{yy + r:.1f} L{cx + w / 2:.1f},{base} Z' fill='{SERIES[0]}'>"
                   f"<title>{html.escape(lab)}: {c} responses</title></path>")
        if n <= 16:
            out.append(f"<text x='{cx:.1f}' y='{yy - 5:.1f}' text-anchor='middle' class='ax'>{c}</text>")
        if i % step == 0:
            out.append(f"<text x='{cx:.1f}' y='{H - 10}' text-anchor='middle' class='ax'>{html.escape(lab)}</text>")
    return "".join(out) + "</svg>"


def heat(v):
    if v is None:
        return "<td class='num'>-</td>"
    return f"<td class='num' style='background:rgba(72,152,184,{(v - 1) / 4 * 0.6:.2f})'>{v:.1f}</td>"


def group_table(title, groups, limit=15):
    e = html.escape
    rows = sorted(groups.items(), key=lambda kv: -len(kv[1]))[:limit]
    head = "".join(f"<th class='num'>{e(SHORT[k])}</th>" for k in RKEYS)
    body = ""
    for name, answers in rows:
        cells = "".join(heat(mean([a.get(k) for a in answers])) for k in RKEYS)
        overall = mean([a.get(k) for a in answers for k in RKEYS])
        body += f"<tr><td>{e(name)}</td><td class='num'>{len(answers)}</td>{cells}{heat(overall)}</tr>"
    if not body:
        return ""
    return (f"<h3>{e(title)}</h3><div class='scroll'><table><tr><th>{e(title.replace('By ', '').capitalize())}</th>"
            f"<th class='num'>Responses</th>{head}<th class='num'>Overall</th></tr>{body}</table></div>")


CSS = """
:root{--brand:#4898b8;--dark:#1f6580;--soft:#e8f3f8;--bg:#f2f7f9;--ink:#1c2b33;--line:#c9dbe3;--muted:#51636c}
*{box-sizing:border-box}body{font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;margin:0;background:var(--bg);color:var(--ink);line-height:1.45}
.band{background:#fff;border-bottom:3px solid var(--brand)}.wrap{max-width:1040px;margin:auto;padding:10px 16px;display:flex;align-items:center;gap:12px}
.wrap img{height:52px;width:auto}.wrap h1{margin:0;font-size:1.3rem;color:var(--dark)}.wrap nav{margin-left:auto;display:flex;gap:14px;font-size:.95rem}
main{max-width:1040px;margin:auto;padding:8px 16px 40px}a{color:var(--dark)}
h2{font-size:1.15rem;margin:28px 0 8px;color:var(--dark)}h3{font-size:1rem;margin:20px 0 6px}
.card{background:#fff;border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:12px 0}
.filters{display:flex;flex-wrap:wrap;gap:10px;align-items:end}.filters label{display:flex;flex-direction:column;font-size:.8rem;color:var(--muted);gap:2px}
.filters select,.filters input[type=date]{padding:7px;border:1px solid var(--line);border-radius:8px;font:inherit;color:var(--ink);background:#fff}
.filters .chk{flex-direction:row;align-items:center;gap:6px;font-size:.9rem;color:var(--ink);padding-bottom:8px}
button{font:inherit;padding:8px 14px;border:1px solid var(--dark);border-radius:8px;background:var(--dark);color:#fff;cursor:pointer}
button.alt{background:#fff;color:var(--dark)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.kpi{background:#fff;border:1px solid var(--line);border-radius:12px;padding:12px 14px}.kpi b{display:block;font-size:1.7rem;color:var(--dark);line-height:1.2}.kpi span{font-size:.85rem;color:var(--muted)}
.scroll{overflow-x:auto}table{border-collapse:collapse;background:#fff;width:100%}
td,th{border:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top;font-size:.92rem}th{background:var(--soft)}
.num{text-align:center;font-variant-numeric:tabular-nums}
summary{padding:9px 6px;border-bottom:1px solid var(--line);cursor:pointer}details.r{background:#fff}
.alert{margin:12px 0;border:2px solid #b91c1c;border-radius:12px;padding:0 16px;background:#fef2f2}.alert ul{max-height:220px;overflow:auto}.warn{color:#b45309}.en td{background:#ecfdf5}
.pill{display:inline-block;padding:0 8px;border-radius:99px;background:var(--soft);font-size:.8rem;color:var(--dark)}
.pill.low{background:#fde8e8;color:#9b1c1c}
svg{width:100%;height:auto;display:block}svg .grid{stroke:#e1e8ec;stroke-width:1}svg .ax{font-size:11px;fill:var(--muted)}svg .lab{font-size:12px;fill:var(--ink)}
svg .cross{stroke:#8a9aa3;stroke-width:1;stroke-dasharray:3 3}svg .hit{fill:transparent}
.legend{display:flex;gap:16px;flex-wrap:wrap;font-size:.85rem;margin:0 0 6px}.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}
#tip{position:fixed;display:none;pointer-events:none;background:#fff;border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:.85rem;box-shadow:0 2px 8px rgba(0,0,0,.15);z-index:5}
@media print{.filters,nav,button{display:none}}
"""
JS = """
const tip=document.getElementById('tip');
document.querySelectorAll('svg.lc').forEach(svg=>{
  const tips=JSON.parse(svg.dataset.tips),cross=svg.querySelector('.cross');
  svg.querySelectorAll('.hit').forEach(h=>{
    h.addEventListener('pointermove',ev=>{
      cross.setAttribute('x1',h.dataset.x);cross.setAttribute('x2',h.dataset.x);cross.style.display='';
      tip.innerHTML=tips[h.dataset.i];tip.style.display='block';
      tip.style.left=Math.min(ev.clientX+14,innerWidth-190)+'px';tip.style.top=(ev.clientY+14)+'px';
    });
    h.addEventListener('pointerleave',()=>{cross.style.display='none';tip.style.display='none'});
  });
});
"""


@app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(admin)])
def dashboard(course: str = "", state: str = "", building: str = "", start: str = "", end: str = "", low: str = ""):
    f = filters_from(course, state, building, start, end, low)
    rows, found, job_by_id, states = fetch(f)
    e = html.escape
    parsed = [(r, json.loads(r["answers"])) for r in rows]
    back = "/admin?" + urlencode(f)
    answers = [a for _, a in parsed]

    # headline numbers
    overall = mean([a.get(k) for a in answers for k in RKEYS])
    open_count = sum(states.get(r["id"], "new") != "done" for r, _ in parsed)
    kpis = "".join(f"<div class='kpi'><b>{v}</b><span>{e(t)}</span></div>" for t, v in [
        ("Responses", len(rows)),
        ("Average rating (of 5)", f"{overall:.1f}" if overall else "-"),
        ("Low ratings (any 1 or 2)", sum(low_rated(a) for a in answers)),
        ("Not marked Done", open_count),
        ("With voice message", sum(bool(r["audio"]) for r, _ in parsed)),
        ("Voice needs review", sum("_review" in found.get(r["id"], {}) for r, _ in parsed)),
    ])

    # by building / by course
    by_b, by_c = {}, {}
    for r, a in parsed:
        by_b.setdefault(bname(a) or "(not given)", []).append(a)
        by_c.setdefault(r["course"], []).append(a)
    by_g = {}
    for r, a in parsed:
        by_g.setdefault(COURSE_GROUP.get(r["course"], "Other"), []).append(a)
    tables = group_table("By program group", by_g) + group_table("By course", by_c, 30) + group_table("By building", by_b, 25)

    # trends over time
    mode = bucket_mode(rows)
    trend = ""
    if mode:
        buckets = {}
        for r, a in parsed:
            buckets.setdefault(bucket_key(r["created"], mode), []).append(a)
        keys = sorted(buckets)
        labels = [bucket_label(k, mode) for k in keys]
        series = [(SHORT[k], SERIES[i], [mean([a.get(k) for a in buckets[b]]) for b in keys]) for i, k in enumerate(RKEYS)]
        legend = "".join(f"<span><i style='background:{c}'></i>{e(nm)}</span>" for nm, c, _ in series)
        per = {"day": "day", "week": "week", "month": "month"}[mode]
        table = "".join(
            f"<tr><td>{e(lab)}</td><td class='num'>{len(buckets[b])}</td>"
            + "".join(f"<td class='num'>{v[i]:.1f}</td>" if v[i] is not None else "<td class='num'>-</td>" for _, _, v in series)
            + "</tr>" for i, (b, lab) in enumerate(zip(keys, labels)))
        head = "".join(f"<th class='num'>{e(nm)}</th>" for nm, _, _ in series)
        trend = (
            f"<h2>Trends (by {per})</h2><div class='card'><p class='legend'>{legend}</p>{line_chart(labels, series)}</div>"
            f"<div class='card'><b>Responses per {per}</b>{bar_chart(labels, [len(buckets[b]) for b in keys])}</div>"
            f"<details><summary>Show the numbers as a table</summary><div class='scroll'><table><tr><th>Period</th><th class='num'>Responses</th>{head}</tr>{table}</table></div></details>"
        )
    elif rows:
        trend = "<h2>Trends</h2><p>Trend charts appear once responses come in on at least two different days.</p>"

    # program experience
    total = len(answers) or 1
    counts = "".join(
        f"<tr><td>{e(label[0])}</td><td class='num'>{sum(k in a.get('had', []) for a in answers)}</td>"
        f"<td class='num'>{sum(k in a.get('reduced', []) for a in answers)}</td>"
        f"<td class='num'>{100 * sum(k in a.get('had', []) for a in answers) // total}%</td></tr>"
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
        flag = " <b class='warn'>Review</b>" if review else ""
        avg = mean([a.get(k) for k in RKEYS])
        pill = f" <span class='pill{' low' if low_rated(a) else ''}'>{avg:.1f}{' low' if low_rated(a) else ''}</span>" if avg else ""
        items += (
            f"<details class='r'><summary>{r['created']} | {e(a.get('name', ''))} | {e(bname(a))} | {e(r['course'])} | {r['lang']} | "
            f"{STATES[st]}{pill}{flag}</summary>{note}{form}<table>{details}</table>{player}</details>"
        )

    opt = lambda items_, cur: "".join(f"<option value='{e(v)}'{' selected' if v == cur else ''}>{e(t)}</option>" for v, t in items_)
    course_opts = opt([("", "All courses")], f["course"]) + "".join(
        f"<optgroup label='{e(g['group'])}'>" + opt([(c, c) for c in g["items"]], f["course"]) + "</optgroup>" for g in COURSE_GROUPS)
    building_opts = opt([("", "All buildings")] + [(n, f"{n} ({c})") for n, c in all_buildings()], next(
        (n for n, _ in all_buildings() if n.casefold() == f["building"].casefold()), ""))
    state_opts = opt([("", "Any status")] + list(STATES.items()), f["state"])
    export = "/admin/export.csv?" + urlencode(f)
    return (
        "<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Feedback dashboard</title><link rel='icon' href='/static/logo.jpg'>"
        f"<style>{CSS}</style><div class='band'><div class='wrap'><img src='/static/logo.jpg' alt=''><h1>Feedback dashboard</h1>"
        f"<nav><a href='{e(export)}'>Download for Excel (CSV)</a><a href='/admin/qr'>QR code to print</a></nav></div></div><main>"
        "<form class='card filters'>"
        f"<label>Course<select name='course'>{course_opts}</select></label>"
        f"<label>Building<select name='building'>{building_opts}</select></label>"
        f"<label>Status<select name='state'>{state_opts}</select></label>"
        f"<label>From<input type='date' name='start' value='{e(f['start'])}'></label>"
        f"<label>To<input type='date' name='end' value='{e(f['end'])}'></label>"
        f"<label class='chk'><input type='checkbox' name='low' value='1'{' checked' if f['low'] else ''}>Low ratings only</label>"
        "<button>Show</button><a href='/admin'><button type='button' class='alt'>Clear</button></a></form>"
        f"{follow}<div class='kpis'>{kpis}</div>{trend}"
        f"<h2>Ratings (average out of 5; darker = higher)</h2>{tables or '<p>No responses yet.</p>'}"
        "<h2>Program experience</h2><div class='scroll'><table><tr><th>Item</th><th class='num'>Had before</th>"
        f"<th class='num'>Program helped reduce</th><th class='num'>% had before</th></tr>{counts}</table></div>"
        f"<h2>Responses ({len(rows)})</h2>{items or '<p>No responses match these filters.</p>'}</main>"
        f"<div id='tip'></div><script>{JS}</script>"
    )


def cell(value):
    """Stop spreadsheet programs from running text that starts like a formula."""
    s = str(value)
    if s and (s[0] in "=@\t\r" or (s[0] in "+-" and not re.fullmatch(r"[+-][\d\s()-]*", s))):
        return "'" + s
    return s


@app.get("/admin/export.csv", dependencies=[Depends(admin)])
def export(course: str = "", state: str = "", building: str = "", start: str = "", end: str = "", low: str = ""):
    rows, found, _, states = fetch(filters_from(course, state, building, start, end, low))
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
def qr_page(request: Request, url: str = ""):
    import segno

    proto = request.headers.get("x-forwarded-proto")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    guess = PUBLIC_URL or (f"{proto}://{host}" if proto and host else str(request.base_url))
    base = (url if re.fullmatch(r"https?://[^\s<>\"']+", url) else guess).rstrip("/") + "/"
    e = html.escape
    local = any(x in base for x in ("localhost", "127.0.0.1", "0.0.0.0"))
    warn = ("<p class='bad'>This address only works on this computer. Type the real web address above and press Make QR.</p>"
            if local else "")
    main = segno.make(base, error="m").svg_inline(scale=8, border=2)
    cards = ""
    for name, link in [(c, f"{base}?course={quote(c)}") for c in COURSES]:
        svg = segno.make(link, error="m").svg_inline(scale=5, border=2)
        cards += f"<div class='c'>{svg}<h3>{e(name)}</h3><small>{e(link)}</small></div>"
    return (
        "<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>QR code</title>"
        "<link rel='icon' href='/static/logo.jpg'><style>body{font-family:system-ui,sans-serif;margin:16px;color:#1c2b33;max-width:900px}"
        "input{padding:8px;width:min(420px,100%);border:1px solid #b7ccd6;border-radius:8px;font:inherit}"
        "button{padding:8px 14px;border:1px solid #1f6580;border-radius:8px;background:#1f6580;color:#fff;font:inherit;cursor:pointer}"
        ".bad{color:#b91c1c;font-weight:600}.main{text-align:center;border:1px solid #c9dbe3;border-radius:12px;padding:16px;margin:16px 0}"
        ".main svg{width:300px;height:300px}.g{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px}"
        ".c{border:1px solid #ccc;padding:12px;text-align:center;break-inside:avoid}.c svg{width:180px;height:180px}small{word-break:break-all}"
        "@media print{form,button,details>summary,p{display:none}}</style><h1>QR code for the feedback form</h1>"
        "<form method='get'><label>Web address of the form<br>"
        f"<input name='url' value='{e(base)}'></label> <button>Make QR</button></form>{warn}"
        f"<div class='main'>{main}<h2>Scan to give feedback</h2><small>{e(base)}</small></div>"
        "<p><button onclick='print()'>Print</button></p>"
        "<details><summary>QR codes for a single course (not needed: people choose their course on the form)</summary>"
        f"<div class='g'>{cards}</div></details>"
    )
