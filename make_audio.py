"""Pre-records every text in form.json as an audio clip, once. Run on a GPU machine (Colab).

    python make_audio.py --engine parler              # recommended: Indic Parler-TTS (Apache-2.0)
    python make_audio.py --engine parler --lang kn    # only one language
    python make_audio.py --engine mms                 # lighter, but its licence is NON-COMMERCIAL
    python make_audio.py --engine fake                # beeps, only for testing the plumbing

Writes tts/<language>/<id>.mp3 and tts/review.csv (id, language, text) for native speakers to check.
Re-running skips clips that already exist: delete a clip to make it again. Needs ffmpeg.
Change any text in form.json -> run again, only the new texts are recorded.
"""
import argparse
import csv
import json
import re
import subprocess
import tempfile
import wave
from pathlib import Path

BASE = Path(__file__).parent
LANGS = ["en", "hi", "kn", "ta", "te"]
RUPEES = ["rupees", "रुपये", "ರೂಪಾಯಿ", "ரூபாய்", "రూపాయలు"]


def h32(text, seed):
    """Must match hash() in index.html, which runs in the browser."""
    h, raw = seed, text.encode("utf-16-le")
    for i in range(0, len(raw), 2):
        h = ((h ^ (raw[i] | raw[i + 1] << 8)) * 16777619) & 0xFFFFFFFF
    return f"{h:08x}"


def clip_id(text):
    return h32(text, 2166136261) + h32(text, 305419896)


def spoken(text, li):
    """'INR 2,000' is read as '2,000 rupees' in the language of the clip."""
    return re.sub(r"INR\s*([\d,]+)", lambda m: f"{m.group(1)} {RUPEES[li]}", text)


def all_texts():
    """Every list of 5 strings in form.json is one text in the 5 languages."""
    found = [set() for _ in LANGS]

    def walk(node):
        if isinstance(node, list) and len(node) == 5 and all(isinstance(x, str) for x in node):
            for i, t in enumerate(node):
                found[i].add(t)
        elif isinstance(node, list):
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            for x in node.values():
                walk(x)

    walk(json.loads((BASE / "form.json").read_text(encoding="utf-8")))
    return [sorted(s) for s in found]


def save_mp3(samples, rate, path):
    import numpy as np

    samples = np.asarray(samples, dtype="float32").squeeze()
    peak = float(np.abs(samples).max()) or 1.0
    pcm = (samples / peak * 0.9 * 32767).astype("int16")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "a.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(rate))
            w.writeframes(pcm.tobytes())
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-ac", "1", "-b:a", "48k", str(path)],
            check=True, timeout=120,
        )


class Fake:
    def __call__(self, text, li):
        import numpy as np

        seconds = min(0.2 + 0.03 * len(text), 3)
        t = np.arange(int(16000 * seconds)) / 16000
        return np.sin(2 * np.pi * (300 + 80 * li) * t), 16000


class Parler:
    def __init__(self, description):
        import torch
        from parler_tts import ParlerTTSForConditionalGeneration
        from transformers import AutoTokenizer

        self.torch = torch
        self.device = "cuda:0" if torch.cuda.is_available() else "cpu"
        name = "ai4bharat/indic-parler-tts"
        self.model = ParlerTTSForConditionalGeneration.from_pretrained(name).to(self.device)
        self.tok = AutoTokenizer.from_pretrained(name)
        self.desc_tok = AutoTokenizer.from_pretrained(self.model.config.text_encoder._name_or_path)
        self.description = description

    def __call__(self, text, li):
        d = self.desc_tok(self.description, return_tensors="pt").to(self.device)
        p = self.tok(text, return_tensors="pt").to(self.device)
        with self.torch.no_grad():
            out = self.model.generate(
                input_ids=d.input_ids, attention_mask=d.attention_mask,
                prompt_input_ids=p.input_ids, prompt_attention_mask=p.attention_mask,
            )
        return out.cpu().numpy().squeeze(), self.model.config.sampling_rate


class Mms:
    CODES = ["eng", "hin", "kan", "tam", "tel"]

    def __init__(self):
        self.cache = {}

    def __call__(self, text, li):
        import torch
        from transformers import AutoTokenizer, VitsModel

        if li not in self.cache:
            name = f"facebook/mms-tts-{self.CODES[li]}"
            self.cache[li] = (AutoTokenizer.from_pretrained(name), VitsModel.from_pretrained(name).eval())
        tok, model = self.cache[li]
        with torch.no_grad():
            wave_ = model(**tok(text, return_tensors="pt")).waveform
        return wave_.squeeze().numpy(), model.config.sampling_rate


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["parler", "mms", "fake"], required=True)
    ap.add_argument("--lang", default="all", choices=["all", *LANGS])
    ap.add_argument("--speaker", default="", help="speaker name from the Indic Parler-TTS model card, e.g. a female voice for the language")
    ap.add_argument("--description", default="")
    args = ap.parse_args()

    who = f"{args.speaker}'s voice is" if args.speaker else "A female speaker's voice is"
    description = args.description or (
        f"{who} clear, calm and friendly, delivered at a moderate speed, with very clear audio and no background noise."
    )
    engine = {"fake": Fake, "mms": Mms, "parler": lambda: Parler(description)}[args.engine]()
    texts, failed, rows = all_texts(), [], []
    for li, lang in enumerate(LANGS):
        if args.lang not in ("all", lang):
            continue
        for n, text in enumerate(texts[li], 1):
            path = BASE / "tts" / lang / f"{clip_id(text)}.mp3"
            rows.append([lang, path.stem, text])
            if path.exists():
                continue
            try:
                samples, rate = engine(spoken(text, li), li)
                save_mp3(samples, rate, path)
            except Exception as exc:
                failed.append((lang, text, f"{type(exc).__name__}: {exc}"))
            if n % 10 == 0:
                print(f"{lang}: {n}/{len(texts[li])}", flush=True)
    with open(BASE / "tts" / "review.csv", "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows([["language", "clip", "text"], *rows])
    print(f"done, {len(failed)} failed")
    for item in failed[:20]:
        print("FAILED", item)


if __name__ == "__main__":
    main()
