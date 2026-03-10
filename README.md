# Selva

Wildlife surveillance and forest response platform built with Django.

## Setup

1. Create and activate a virtual environment.
2. Install dependencies:
   `pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and fill in the values you need.
4. Run migrations:
   `python manage.py migrate`
5. Start the server:
   `python manage.py runserver`

## Checks

- `python manage.py check`
- `python manage.py test main offices`

## Production

- Copy `.env.production.example` to your production environment and fill in real values.
- Set `DJANGO_ENV=production`.
- Set a real `DJANGO_SECRET_KEY`.
- Set PostgreSQL environment variables.
- Set `DJANGO_ALLOWED_HOSTS`.
- Set `DJANGO_CSRF_TRUSTED_ORIGINS` for your HTTPS domains.
- Run:
  `python manage.py migrate`
- Run:
  `python manage.py collectstatic --noinput`
- Validate:
  `python manage.py check --deploy`
- Serve the app with a WSGI server behind HTTPS and a reverse proxy.

The app now fails fast if production mode is enabled without a real secret key or required database settings.
