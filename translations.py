"""Work with the translations in form.json.

  python translations.py export ta            make review/ta.csv  (English | current text | your correction)
  python translations.py import ta review/ta.csv   apply the corrections column back into form.json
  python translations.py add ml drafts.csv    add a new language (code must already be in languages.json, as the LAST entry);
                                              drafts.csv has two columns: English text, translation

Texts are matched by their English wording, so one correction applies everywhere that English text is used.
After changing texts, run make_audio.py again: only clips for changed texts are made.
"""
import csv
import json
import sys
from pathlib import Path

BASE = Path(__file__).parent
FORM = BASE / "form.json"
LANGS = [x["code"] for x in json.loads((BASE / "languages.json").read_text(encoding="utf-8"))]


def lists(node, n):
    """Every list of n strings in form.json is one text in the n languages (English first)."""
    if isinstance(node, list) and len(node) == n and all(isinstance(x, str) for x in node):
        yield node
    elif isinstance(node, list):
        for x in node:
            yield from lists(x, n)
    elif isinstance(node, dict):
        for x in node.values():
            yield from lists(x, n)


def load():
    return json.loads(FORM.read_text(encoding="utf-8"))


def save(form):
    FORM.write_text(json.dumps(form, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def read_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [row for row in csv.reader(f)]


def export(code):
    i = LANGS.index(code)
    form = load()
    seen, rows = set(), [["English", "Current text", "Your correction (leave blank if fine)"]]
    for item in lists(form, len(LANGS)):
        if item[0] not in seen:
            seen.add(item[0])
            rows.append([item[0], item[i], ""])
    Path("review").mkdir(exist_ok=True)
    out = Path("review") / f"{code}.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows(rows)
    print(f"wrote {out} with {len(rows) - 1} texts")


def apply(code, path):
    i = LANGS.index(code)
    fixes = {r[0]: r[2].strip() for r in read_rows(path)[1:] if len(r) >= 3 and r[2].strip()}
    form, changed = load(), 0
    for item in lists(form, len(LANGS)):
        if item[0] in fixes and item[i] != fixes[item[0]]:
            item[i] = fixes[item[0]]
            changed += 1
    save(form)
    print(f"{changed} texts changed. Now run make_audio.py for {code} (only changed texts are remade).")


def add(code, path):
    if LANGS.index(code) != len(LANGS) - 1:
        sys.exit("The new language must be the last entry in languages.json")
    n = len(LANGS) - 1
    drafts = {r[0]: r[1].strip() for r in read_rows(path) if len(r) >= 2 and r[1].strip()}
    form, missing = load(), set()
    for item in lists(form, n):
        if item[0] in drafts:
            item.append(drafts[item[0]])
        else:
            item.append(item[0])  # placeholder: English, so the form still works
            missing.add(item[0])
    save(form)
    print(f"added {code}. {len(missing)} texts had no translation and use English for now:")
    for m in sorted(missing):
        print("  ", m)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "export" and len(sys.argv) == 3:
        export(sys.argv[2])
    elif cmd == "import" and len(sys.argv) == 4:
        apply(sys.argv[2], sys.argv[3])
    elif cmd == "add" and len(sys.argv) == 4:
        add(sys.argv[2], sys.argv[3])
    else:
        print(__doc__)
