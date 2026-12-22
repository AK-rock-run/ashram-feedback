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

# ashram-feedback
A multilingual and voice integrated feedback form for participants and candidates form different languages and helps in some different cases 
