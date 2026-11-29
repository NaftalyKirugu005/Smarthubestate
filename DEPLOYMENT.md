# SmartEstateHub deployment checklist

## Before the first deploy
1. Copy `.env.example` to `.env` on the server and fill it in. Never commit `.env`.
2. Generate a new SECRET_KEY:
   `python -c "from django.core.management.utils import get_random_secret_key as g; print(g())"`
3. Set `DEBUG=0`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` (with https://) and `DATABASE_URL` (PostgreSQL).
4. Install packages: `pip install -r requirements.txt` plus `gunicorn` and `psycopg[binary]` on the server.

## Every deploy
    python manage.py migrate
    python manage.py collectstatic --noinput
    python manage.py check --deploy
    gunicorn config.wsgi

## After the site is live on HTTPS
- Raise `SECURE_HSTS_SECONDS` (for example 31536000) once HTTPS works everywhere.
- Create the first landlord: `python manage.py createsuperuser`, then set its Role to Landlord in /admin/.
- Daily rent reminders: schedule `python manage.py send_rent_reminders` (cron on Linux, for example `0 8 * * *`).
- Real email: set `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`.
- SMS: `pip install africastalking`, then set `SMS_ENABLED=1`, `AT_USERNAME`, `AT_API_KEY`.
- Back up the database regularly and test restoring a backup.