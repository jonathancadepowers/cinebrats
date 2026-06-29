# cinebrats

A Django project.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Running

```bash
source .venv/bin/activate
python manage.py migrate
python manage.py runserver
```

The site will be available at http://127.0.0.1:8000/.

## Creating an app

```bash
python manage.py startapp <app_name>
```

Then add `<app_name>` to `INSTALLED_APPS` in `cinebrats/settings.py`.
