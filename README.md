# Ashram Feedback

## Run (Windows PowerShell)
    python -m pip install -r requirements.txt
    $env:ADMIN_PASSWORD="choose-a-long-password"
    python -m uvicorn app:app --port 8000

Form: http://localhost:8000   Dashboard: http://localhost:8000/admin (any username)

- Courses: edit courses.json. Questions and translations: edit form.json. Then restart.
- Data: the data/ folder (database and voice files). Back it up; never commit it.
- Phones need HTTPS for voice recording.
- Before real use: HTTPS, and a native speaker to check hi/kn/ta/te text.

## Not built yet
Speech-to-text and translation to English, offline saving, spam limits, comment status tracking.

## Translation worker
worker.py turns voice messages into text and translates comments to English. It uses the same
database as the form, and the dashboard shows the English next to the original.

- Needs Python 3.11/3.12, ffmpeg and `pip install -r requirements-worker.txt` (big download, a few GB).
- Test the plumbing without models: `FAKE=1 python worker.py --once`
- Test the real models: `python worker.py --try-text "खाना बहुत अच्छा था" --lang hi`
  and `python worker.py --try-audio recording.webm --lang hi`
- Keep it running: `python worker.py`
- Text mostly in English letters is treated as English and not translated (Hinglish typed in English letters stays as is).
- The IndicConformer model may need you to accept its terms on huggingface.co and log in first.

## Dashboard (/admin)
- Each response has a status (New / In progress / Done); filter by course and status.
- Anyone who ticked suicidal tendency stays in the red follow-up box until marked Done.
- "Download for Excel (CSV)" exports the current filter, with English translations.
- "QR codes to print": one code for the form and one per course (opens with the course chosen).
  Set PUBLIC_URL (for example https://feedback.yourashram.org) on the server so the codes carry the right address.
- Voice: people choose the language they will speak. The worker uses the rnnt decoder
  (set ASR_DECODER=ctc to switch back) and marks doubtful transcripts "Needs review".

## Read aloud
Every question has a speaker button. It plays a pre-recorded clip from tts/<language>/ and, if a clip is
missing, a voice installed on the phone (Hindi is usually there; Kannada, Tamil and Telugu depend on the phone).
- Make the clips ONCE, on a GPU machine such as Colab: `python make_audio.py --engine parler`
  (needs ffmpeg and `pip install git+https://github.com/huggingface/parler-tts.git`; Hugging Face login as for the worker).
- Copy the tts/ folder into the project and commit it to Git (about 10 MB). The form needs no model to play it.
- tts/review.csv lists every text with its clip name: have a native speaker listen and check each language.
- Changed a question in form.json? Run make_audio.py again: only new texts are recorded. Delete a clip to redo it.
- `--engine mms` is lighter but its licence is non-commercial (CC-BY-NC): check with the ashram before using it.

## Server install and handover
See HANDOVER.md and deploy/setup.sh (Ubuntu, HTTPS via Caddy, auto-start, nightly backup).

## Look and feel
Colours come from the logo in `static/logo.jpg` (replace that file to change it; keep it a similar shape).

## Voice recording
Up to 2 minutes. The timer turns red for the last 10 seconds; at 2:00 recording stops with two beeps and a message
in the form language. After recording, people can play it back or press "Delete and record again".
The button texts are in `voice_ui` in form.json (no read-aloud clips are needed for them).

## Dashboard filters and trends
Filters: course, building, status, date range, "low ratings only" (any rating 1 or 2). The same filters apply to the CSV download.
Averages by building and by course, weekly/daily trend lines, responses per day or week, and a table version of the charts.
Building is free text on the form, so spellings are grouped ignoring capital letters and extra spaces only.
Later improvement: a fixed building list (needs the ashram's list of buildings).

## Courses and buildings
- `courses.json`: groups of courses shown in the dropdown (edit, then restart).
- `buildings.json`: the accommodation list. People search by typing and must pick from the list; the server rejects anything else.
  "Others" is the last entry. Add or fix names here, then restart.

## Nothing is compulsory
No field is required. A form with some answers missing is saved. Only a completely empty form is refused
(message `v_empty` in form.json). Phone, e-mail and building are not checked. A building typed by hand is kept as typed.

## Staff work (/admin/work)
Four lists built from the responses: Needs attention (low ratings, ticked suicidal tendency), Praise (very high rating with a comment, or starred),
Seva calls (people who said yes to seva) and Calls due. Each person has Call and WhatsApp buttons, a call status, a next-call date, HRMS profile,
"link shared" and a staff note. Marking "Called" sets the next call `SEVA_RECALL_DAYS` days later (default 15, set in `/etc/feedback.env`).
Each list downloads as CSV.

## Course names
Course and group names are stored in English (that is what staff see and what is saved). Participants see them in their language: `course_names` and `group_names` in form.json, corrected through the same review CSVs. A new course needs its English name in `courses.json` and an entry in `course_names`.

## Languages
`languages.json` lists every language: code, name, `enabled`, the IndicTrans2 code, script range, the word for rupees and the read-aloud voices.
Malayalam (`ml`) is `enabled: false` until a native speaker has checked it. To preview it, open the form with `?preview=1`.
To add a language: add an entry, then `python translations.py export <code>` / `add <code> file.csv` (see translations.py), run `make_audio.py --lang <code>`, and set `enabled` to true.
To fix wording: `python translations.py export <code>`, edit the "correction" column, `python translations.py import <code> file.csv`.

## Spoken numbers
`spoken.json` says how amounts (INR 500), counts, digits and labels such as Tamil "Phone No." are spoken. Edit it, then remake clips with `make_audio.py --match <text> --force`.

## Read-aloud voice
`make_audio.py` uses one named Indic Parler-TTS speaker per language (SPEAKERS in the file) so the voice stays the same.
Compare voices first:  `python make_audio.py --engine parler --lang hi --sample`  (writes tts/samples/).
To remake clips with another voice:  `python make_audio.py --engine parler --lang hi --speaker Rohit --force`

## See the dashboard with sample data
`python seed_demo.py` fills a separate `demo_data` folder with 150 made-up responses (never your real `data/`).
Run the server with `DATA_DIR=demo_data` (PowerShell: `$env:DATA_DIR="demo_data"`) and open /admin. Delete `demo_data` afterwards.

## QR code
/admin/qr shows one QR code for the form. If the address under it is wrong (for example localhost), type the real address in the box and press Make QR.
Per-course codes are optional and tucked away; people choose their course on the form.
