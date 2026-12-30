"""Turns voice messages into text and translates comments to English.

    python worker.py                 keep running, checking for new responses
    python worker.py --once          process what is waiting, then stop
    python worker.py --try-text "..." --lang hi        test translation only
    python worker.py --try-audio file.webm --lang hi   test voice + translation

Uses the same database as app.py (same DATA_DIR / DATABASE_URL settings).
Set FAKE=1 to test the plumbing without downloading any model.
Needs ffmpeg installed for voice messages.
"""
import argparse
import json
import os
import re
import subprocess
import tempfile
import time
import wave
from pathlib import Path

from sqlalchemy import delete, select

from app import AUDIO, REMARKS, engine, jobs, responses, translations

MODEL = os.getenv("TRANSLATE_MODEL", "ai4bharat/indictrans2-indic-en-dist-200M")
ASR_INDIC = "ai4bharat/indic-conformer-600m-multilingual"
ASR_ENGLISH = os.getenv("ENGLISH_ASR_MODEL", "openai/whisper-small")
_LANGS = json.loads((Path(__file__).parent / "languages.json").read_text(encoding="utf-8"))
CODES = {x["code"]: x["trans"] for x in _LANGS if x["trans"]}
MAX_TRIES = 3
DECODER = os.getenv("ASR_DECODER", "rnnt")  # "rnnt" gave better Kannada in testing; "ctc" is the alternative
SCRIPTS = {x["code"]: tuple(x["script"]) for x in _LANGS if x["script"]}


def looks_english(text):
    """True when the text is mostly Latin letters (already English, or typed in Roman script)."""
    letters = [c for c in text if c.isalpha()]
    return not letters or sum(c.isascii() for c in letters) / len(letters) > 0.8


def review_reasons(transcript, lang):
    """Reasons a voice transcript looks unreliable (empty list = looks fine)."""
    words = transcript.split()
    reasons = []
    if len(words) < 3:
        reasons.append("very short or empty")
    if len(words) >= 8 and len(set(words)) / len(words) < 0.35:
        reasons.append("same words repeated (model may be stuck)")
    letters = [c for c in transcript if c.isalpha()]
    if letters and lang in SCRIPTS:
        lo, hi = SCRIPTS[lang]
        if sum(lo <= ord(c) <= hi for c in letters) / len(letters) < 0.7:
            reasons.append("not mostly in the expected script")
    return reasons


CHUNK_WORDS = 30  # speech transcripts have no full stops; the translator drops everything past ~256 tokens


def sentences(text):
    parts = [p.strip() for p in re.split(r"(?<=[.!?।])\s+|\n+", text) if p.strip()]
    out = []
    for part in parts or [text]:
        words = part.split()
        if len(words) <= CHUNK_WORDS:
            out.append(part)
            continue
        n = -(-len(words) // CHUNK_WORDS)          # number of chunks, rounded up
        size = -(-len(words) // n)                 # even sizes, no tiny last piece
        out += [" ".join(words[i:i + size]) for i in range(0, len(words), size)]
    return out or [text]


def to_wav(path):
    """Convert any recording to 16 kHz mono and return it as a list of floats in [-1, 1]."""
    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "a.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-ar", "16000", "-ac", "1", str(out)],
            check=True, timeout=120,
        )
        with wave.open(str(out)) as w:
            raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype("float32") / 32768.0


class FakeModels:
    def translate(self, text, lang):
        return "[EN] " + text

    def transcribe(self, path, lang):
        to_wav(path)  # still checks that ffmpeg can read the recording
        return "voice message text" if lang == "en" else "आवाज़ संदेश"


class Models:
    """Loads each model the first time it is needed."""

    def __init__(self):
        import torch

        self.torch = torch
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self._mt = self._asr = self._whisper = None

    def translate(self, text, lang):
        if self._mt is None:
            from IndicTransToolkit.processor import IndicProcessor
            from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

            tok = AutoTokenizer.from_pretrained(MODEL, trust_remote_code=True)
            net = AutoModelForSeq2SeqLM.from_pretrained(MODEL, trust_remote_code=True).to(self.device).eval()
            self._mt = (tok, net, IndicProcessor(inference=True))
        tok, net, proc = self._mt
        done = []
        parts = sentences(text)
        for i in range(0, len(parts), 8):
            batch = proc.preprocess_batch(parts[i:i + 8], src_lang=CODES[lang], tgt_lang="eng_Latn")
            enc = tok(batch, truncation=True, padding="longest", max_length=256, return_tensors="pt").to(self.device)
            with self.torch.no_grad():
                out = net.generate(**enc, use_cache=True, min_length=0, max_length=256, num_beams=5, num_return_sequences=1)
            decoded = tok.batch_decode(out, skip_special_tokens=True, clean_up_tokenization_spaces=True)
            done += proc.postprocess_batch(decoded, lang="eng_Latn")
        return " ".join(done)

    def transcribe(self, path, lang):
        samples = to_wav(path)
        if lang == "en":
            if self._whisper is None:
                from transformers import pipeline

                self._whisper = pipeline("automatic-speech-recognition", model=ASR_ENGLISH, device=self.device)
            return self._whisper({"raw": samples, "sampling_rate": 16000}, chunk_length_s=30)["text"].strip()
        if self._asr is None:
            from transformers import AutoModel

            self._asr = AutoModel.from_pretrained(ASR_INDIC, trust_remote_code=True)
        wav = self.torch.from_numpy(samples).unsqueeze(0)
        return str(self._asr(wav, lang, DECODER)).strip()


def work_on(row, models):
    """Return {field: (original, english)} for one response."""
    answers, lang = json.loads(row["answers"]), row["lang"]
    result = {}
    for key in REMARKS:
        text = answers.get(key, "")
        if text:
            same = lang == "en" or looks_english(text)
            result[key] = (text, text if same else models.translate(text, lang))
    if row["audio"]:
        vlang = answers.get("voice_lang") or lang
        transcript = models.transcribe(AUDIO / row["audio"], vlang)
        same = vlang == "en" or looks_english(transcript)
        result["voice"] = (transcript, transcript if same else models.translate(transcript, vlang))
        reasons = review_reasons(transcript, vlang)
        if reasons:
            result["_review"] = ("", "Voice message: " + "; ".join(reasons))
    return result


def run_once(models):
    with engine.connect() as db:
        finished = select(jobs.c.response_id).where((jobs.c.status == "done") | (jobs.c.tries >= MAX_TRIES))
        rows = db.execute(
            select(responses).where(responses.c.id.not_in(finished)).order_by(responses.c.created).limit(20)
        ).mappings().all()
        tries = {j["response_id"]: j["tries"] for j in db.execute(select(jobs)).mappings()}
    for row in rows:
        rid = row["id"]
        try:
            result, status, error = work_on(row, models), "done", ""
        except Exception as exc:  # keep going; the dashboard shows the failure
            result, status, error = {}, "error", f"{type(exc).__name__}: {exc}"[:500]
        with engine.begin() as db:
            db.execute(delete(translations).where(translations.c.response_id == rid))
            db.execute(delete(jobs).where(jobs.c.response_id == rid))
            for field, (original, english) in result.items():
                db.execute(translations.insert().values(response_id=rid, field=field, original=original, english=english))
            db.execute(jobs.insert().values(response_id=rid, status=status, tries=tries.get(rid, 0) + 1, error=error))
        print(rid, status, error, flush=True)
    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--try-text")
    ap.add_argument("--try-audio")
    ap.add_argument("--lang", default="hi", choices=["en", *CODES])
    args = ap.parse_args()
    models = FakeModels() if os.getenv("FAKE") == "1" else Models()
    if args.try_text:
        print(models.translate(args.try_text, args.lang))
    elif args.try_audio:
        text = models.transcribe(args.try_audio, args.lang)
        print("Transcript:", text)
        if args.lang != "en":
            print("English:", models.translate(text, args.lang))
    else:
        while True:
            count = run_once(models)
            if args.once:
                break
            if not count:
                time.sleep(30)


if __name__ == "__main__":
    main()
