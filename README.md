# Fix Bhai backend

Post a home problem, nearby technicians are told at once, agree on a price, get it fixed. This is the server (FastAPI) for the Fix Bhai phone app, which has its own repository.

    ./start.sh                 # http://localhost:8000, API list at /api/docs

Settings are optional: copy `.env.example` to `.env`.

Sample accounts (password `demo1234`): `.venv/bin/python -m app.manage demo`. Never run this on a public server.

| Who | Phone |
| --- | --- |
| Customer | 01700000001 |
| Technician, electric (Savar) | 01800000001 |
| Technician, water and electric (Hemayetpur) | 01800000002 |

## How the price is settled

1. The customer sees a usual price range and makes an offer.
2. The first technician to accept that offer gets the job.
3. Or a technician calls the customer to bargain, enters the price they agreed and sends a request. The customer accepts or declines it. The customer can also change the offer.

A job has three steps: posted, agreed, finished. The technician picks 15, 30 or any number of minutes up to 30 (`Eta` in `app/schemas.py`, and `maxEta` in the mobile app), and the clock starts when the job is agreed.
Both sides see the countdown until the technician presses "I've arrived". If time runs out first, both are told, and the customer is asked to call once more and may then reject the technician, which puts the job back in front of the others.

While the clock runs, the technician's app sends its location (also with the screen off) and the customer's app shows it moving on a map. It stops on arrival.
Directions inside the app come from the free public OSRM server (`app/routes.py`). It is meant for testing and does not know about traffic: before launch, run your own OSRM or use a paid service.

Edit the starting ranges in `app/categories.py`. After 10 finished jobs in a category, the range comes from what people really paid.

Nearby technicians with the right skill see the address and phone number of an open job. Once someone takes it, the others no longer see either. The customer sees a technician's number once that technician has the job.

Customers have a "Top technicians" page: everyone who travels as far as their address, best rated first, without phone numbers. The address is the one saved in their profile, or the one from their last job until they save one.

## Layout

- `app/main.py` all endpoints, `jobs.py` who sees what, `notify.py` live updates and push, `manage.py` owner's commands
- `data/` database, photos and the Firebase key. Back this folder up.

## Notifications to closed apps

Add Firebase (free). In the Firebase console: Project settings, Service accounts, Generate new private key. Save it as `data/firebase.json`, keep it secret, and restart. The app needs its own file from the same project; see its README.

## Owner's commands

    .venv/bin/python -m app.manage verify 01XXXXXXXXX      # after you checked a technician's identity
    .venv/bin/python -m app.manage password 01XXXXXXXXX    # someone forgot their password

## Tests

    .venv/bin/pytest

## Going live

- Put the backend behind https and set `COOKIE_SECURE=true` in `.env`.
- Run the backend as **one process** (no `--workers`), since live updates are held in memory. Several processes would need Redis.
- Start it without `--reload`: `.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000`, with a web server such as Caddy or nginx in front for https. Let uploads up to 10 MB through.
- SQLite is fine to begin with. For PostgreSQL set `DATABASE_URL`. This has not been tested yet.
- Map pictures come from OpenStreetMap's free server, which is for light use. Switch to a paid tile provider as you grow.
