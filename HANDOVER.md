# Handover guide (for the ICT team)

## What this is
A web form that replaces the paper feedback form. Participants fill it on their phones in English, Hindi,
Kannada, Tamil or Telugu, can speak their comments, and can listen to every question. Staff use a dashboard
at /admin to read responses (voice is converted to text and translated to English), mark follow-ups, and
download a spreadsheet.

Two programs run on the server:
- **feedback-web**: the form and dashboard (light; 2 GB RAM is enough).
- **feedback-worker**: turns voice into text and English (heavy; about 16 GB RAM, or a GPU for speed). Optional:
  without it the form and dashboard still work, but voice is not transcribed.

## Install (Ubuntu 22.04 / 24.04)
1. Get a web address (e.g. feedback.yourashram.org) pointing to the server, with ports 80 and 443 open.
2. Copy the project folder to the server (or `git clone https://github.com/AK-rock-run/ashram-feedback`).
3. Copy the `tts/` folder in as well if it is not in the repository (it holds the read-aloud audio).
4. Run:  `bash deploy/setup.sh feedback.yourashram.org`
   With the voice worker too:  `WITH_WORKER=1 bash deploy/setup.sh feedback.yourashram.org`
5. Dashboard password: `sudo cat /etc/feedback.env` (line ADMIN_PASSWORD). Dashboard is at /admin; the username can be anything.
6. Worker only: create a free Hugging Face account, accept the terms on the model pages (IndicConformer, Indic Parler-TTS is
   only needed for regenerating audio), create a Read token, put it in /etc/feedback.env as HF_TOKEN=..., then
   `sudo systemctl restart feedback-worker`. The first start downloads several GB of models.

## Everyday tasks
| Task | How |
|---|---|
| Change course list | edit `courses.json` (grouped), then `sudo systemctl restart feedback-web` |
| Change accommodation list | edit `buildings.json`, then restart |
| Add or enable a language | `languages.json` and `translations.py` (see README) |
| Change a question or its translation | edit `form.json`, restart; then regenerate its audio (see below) |
| Staff lists, seva calls | /admin/work (see README). Recall gap: `SEVA_RECALL_DAYS` |
| Print QR codes | /admin/qr |
| Download responses | /admin, "Download for Excel (CSV)" |
| Check it is running | `systemctl status feedback-web feedback-worker` |
| See errors | `journalctl -u feedback-web -n 100` and `journalctl -u feedback-worker -n 100` |
| Restart | `sudo systemctl restart feedback-web feedback-worker` |
| Update the code | `git pull`, then restart |

## Regenerating read-aloud audio after editing text
Needs a GPU machine (Google Colab free GPU works) and a Hugging Face token with access to Indic Parler-TTS:
`python make_audio.py --engine parler` (add `--lang kn` for one language). Copy the new `tts/` folder to the server.
Only changed texts get new clips. `tts/review.csv` lists every text for language checking.

## Backups
`deploy/backup.sh` runs every night at 02:30 and keeps 14 days in the `backups/` folder (database + voice files).
**Copy `backups/` to another place regularly** (another computer, drive or cloud storage); same-disk backups do not
protect against disk failure. To restore: stop feedback-web, copy a `feedback-YYYY-MM-DD.db` to `data/feedback.db`,
unpack `audio-YYYY-MM-DD.tar.gz` inside `data/`, start feedback-web.

## Privacy checklist (decide and record)
- Responses contain names, phone numbers, emails and voice recordings. Keep the dashboard password with a few named people only.
- Decide how long data is kept and who may see it. India's DPDP Rules 2025 duties apply from 13 May 2027; confirm the consent
  wording and retention period with the ashram's legal/admin team.
- Anyone who ticks "suicidal tendency" appears in a red follow-up box until marked Done. Assign one named person to check it daily.
- Never put `/etc/feedback.env`, the `data/` folder or the Hugging Face token into GitHub.

## When something goes wrong
- Form does not open: `systemctl status caddy feedback-web`; check the web address still points to the server.
- Voice recording button does nothing on phones: the site must be on https://.
- Responses say "pending" for voice for long: the worker is stopped or slow; check `journalctl -u feedback-worker`.
- Wrong or odd transcript: it is flagged "Needs review"; a staff member who knows the language should correct it.

## Known limits
Speech-to-text and translation are machine-made and can be wrong, especially with noise or mixed languages.
Hindi/Kannada/Tamil/Telugu form text and audio should be checked by native speakers. Speed on CPU-only servers has not been measured.
