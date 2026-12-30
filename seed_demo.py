"""Fill a SEPARATE demo database with made-up responses, to see the dashboard with data.

    python seed_demo.py                  (writes demo_data/feedback.db, never your real data/)
    $env:DATA_DIR="demo_data"; python -m uvicorn app:app --port 8000     (then open /admin)
Delete the demo_data folder when done.
"""
import json
import os
import random
import sys
import uuid
from datetime import datetime, timedelta

os.environ["DATA_DIR"] = sys.argv[1] if len(sys.argv) > 1 else "demo_data"
import app  # noqa: E402  (must come after DATA_DIR is set)

random.seed(7)
bias = {}
now = datetime.now().replace(minute=0, second=0, microsecond=0)
issues, ratings = [k for k in app.FORM["issues"] if k != "suicidal"], list(app.FORM["ratings"])
with app.engine.begin() as db:
    for i in range(150):
        building = random.choice(app.BUILDINGS[:25])
        bias.setdefault(building, random.uniform(-0.8, 0.6))
        course = random.choice(app.COURSES)
        when = now - timedelta(days=random.randint(0, 40), hours=random.randint(0, 10))
        a = {"name": f"Demo Person {i}", "uid": "", "phone": f"98765{10000 + i}", "occupation": "Demo",
             "building": building, "room": str(100 + i % 50), "email": f"demo{i}@example.com"}
        for k in ratings:
            a[k] = max(1, min(5, round(random.gauss(3.9 + bias[building] + (40 - (now - when).days) / 80, 0.9))))
        a["had"] = random.sample(issues, random.randint(0, 2))
        a["reduced"] = random.sample(issues, random.randint(0, 2))
        if i in (11, 90):
            a["had"].append("suicidal")  # two cases so the red follow-up box can be seen
        if i % 4 == 0:
            a["willing"] = ["yes"]
            a["skills"] = random.sample(list(app.FORM["skills"]), 2)
        if i % 9 == 0:
            a["feedback"] = random.choice(["The course changed how I handle stress. Thank you.", "Everything was very well organised and the teacher was kind."])
        if i % 5 == 0:
            a["teacher"] = random.choice(["Demo Teacher A", "Demo Teacher B"])
        db.execute(app.responses.insert().values(
            id=uuid.uuid4().hex, created=when.strftime("%Y-%m-%d %H:%M:%S"), course=course, lang="en",
            answers=json.dumps(a), audio=""))
print("150 demo responses added to", app.DATA)
