from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import notify as notify_module
from app.config import settings
from app.main import app


def kinds(client):
    return [n["kind"] for n in client.get("/api/notifications").json()]


def accept(client, job, price=300):
    return client.post(f"/api/jobs/{job['id']}/accept", json={"expected_price": price, "eta_minutes": 30})


def bid(client, job, price=450):
    return client.put(f"/api/jobs/{job['id']}/bid", json={"price": price, "eta_minutes": 20, "note": "wire extra"})


def test_only_matching_nearby_available_technicians_are_told(signup, post_job):
    c = signup("customer")
    near = signup("technician")
    plumber = signup("technician", skills=["plumbing"])
    far = signup("technician", lat=24.9, lng=91.8)
    off = signup("technician")
    off.put("/api/me/availability", json={"is_available": False})
    job = post_job(c)
    assert job["nearby_technicians"] == 1
    assert kinds(near) == ["new_job"]
    for t in (plumber, far, off):
        assert kinds(t) == []
    for t in (plumber, far):
        assert t.get(f"/api/jobs/{job['id']}").status_code == 404
        assert accept(t, job).status_code == 404
    assert [j["id"] for j in near.get("/api/jobs/nearby").json()] == [job["id"]]


def test_who_sees_address_and_phone(signup, post_job):
    c, t, other = signup("customer"), signup("technician"), signup("technician")
    job = post_job(c)
    before = t.get(f"/api/jobs/{job['id']}")
    assert before.json()["address"] == "House 5, Savar"
    assert before.json()["customer"]["phone"] == c.phone  # the price is agreed by call
    far = signup("technician", lat=24.9, lng=91.8)
    assert far.get(f"/api/jobs/{job['id']}").status_code == 404
    assert c.phone not in t.get("/api/jobs/nearby").text
    bid(other, job)
    assert other.phone not in c.get(f"/api/jobs/{job['id']}").text

    after = accept(t, job).json()
    assert after["customer"]["phone"] == c.phone
    seen = c.get(f"/api/jobs/{job['id']}").json()
    assert seen["technician"]["phone"] == t.phone and seen["arrival_at"]

    lost = other.get(f"/api/jobs/{job['id']}")
    assert lost.json()["taken"] and lost.json()["address"] is None
    assert c.phone not in lost.text and t.phone not in lost.text
    assert "job_taken" in kinds(other)


def test_simultaneous_accepts_give_one_winner(signup, post_job):
    c = signup("customer")
    techs = [signup("technician") for _ in range(8)]
    for _ in range(3):
        job = post_job(c)
        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(lambda t: accept(t, job).status_code, techs))
        assert sorted(codes) == [200] + [409] * 7


def test_cannot_accept_a_price_that_changed(signup, post_job):
    c, t = signup("customer"), signup("technician")
    job = post_job(c)
    c.put(f"/api/jobs/{job['id']}/offer", json={"price": 250})
    r = accept(t, job, 300)
    assert (r.status_code, r.json()["detail"]) == (409, "price_changed")
    assert accept(t, job, 250).json()["final_price"] == 250


def test_bargaining(signup, post_job):
    c, a, b = signup("customer"), signup("technician"), signup("technician")
    job = post_job(c)
    bid(a, job, 500)
    bid(b, job, 450)
    bid(b, job, 400)  # revises, does not add another
    bids = c.get(f"/api/jobs/{job['id']}").json()["bids"]
    assert [x["price"] for x in bids] == [400, 500]
    url = f"/api/jobs/{job['id']}/bids/{bids[0]['id']}/accept"
    assert c.post(url, json={"expected_price": 450}).json()["detail"] == "bid_gone"
    done = c.post(url, json={"expected_price": 400})
    assert done.json()["final_price"] == 400 and done.json()["status"] == "assigned"
    assert "bid_accepted" in kinds(b) and "job_taken" in kinds(a)
    assert bid(a, job).status_code == 409


def test_reject_and_withdraw(signup, post_job):
    c, a = signup("customer"), signup("technician")
    job = post_job(c)
    bid(a, job)
    bid_id = c.get(f"/api/jobs/{job['id']}").json()["bids"][0]["id"]
    assert c.post(f"/api/jobs/{job['id']}/bids/{bid_id}/reject").json()["bids"] == []
    bid(a, job, 350)
    assert a.delete(f"/api/jobs/{job['id']}/bid").json()["my_bid"]["status"] == "withdrawn"
    r = c.post(f"/api/jobs/{job['id']}/bids/{bid_id}/accept", json={"expected_price": 350})
    assert r.status_code == 409


def test_full_job_and_review(signup, post_job):
    c, t = signup("customer"), signup("technician")
    job = post_job(c)
    url = f"/api/jobs/{job['id']}"
    assert c.post(f"{url}/review", json={"rating": 5}).status_code == 409
    accept(t, job)
    assert t.post(f"{url}/complete").json()["status"] == "completed"
    assert t.post(f"{url}/arrived").status_code == 409
    assert c.post(f"{url}/cancel").status_code == 409
    assert c.post(f"{url}/review", json={"rating": 4, "comment": "good"}).status_code == 201
    assert c.post(f"{url}/review", json={"rating": 1}).status_code == 409
    card = c.get(url).json()["technician"]
    assert (card["rating"], card["jobs_done"]) == (4.0, 1)


def test_technician_backing_out_reopens_the_job(signup, post_job):
    c, a, b = signup("customer"), signup("technician"), signup("technician")
    job = post_job(c)
    accept(a, job)
    after = a.post(f"/api/jobs/{job['id']}/cancel").json()
    assert after["status"] == "open" and after["customer"]["phone"] == c.phone
    assert kinds(c)[0] == "technician_left"
    assert kinds(b).count("new_job") == 2 and kinds(a).count("new_job") == 1
    assert accept(b, job).status_code == 200


def test_outsiders_cannot_touch_a_job(signup, post_job):
    c, other, t, t2 = signup("customer"), signup("customer"), signup("technician"), signup("technician")
    job = post_job(c)
    url = f"/api/jobs/{job['id']}"
    accept(t, job)
    assert other.get(url).status_code == 404
    assert other.post(f"{url}/cancel").status_code == 404
    assert other.put(f"{url}/offer", json={"price": 100}).status_code == 404
    assert t2.post(f"{url}/complete").status_code == 409
    assert t2.post(f"{url}/cancel").status_code == 409
    assert c.post(f"{url}/accept", json={"expected_price": 300, "eta_minutes": 5}).status_code == 403
    assert TestClient(app).get(url).status_code == 401


def test_limits(signup, post_job):
    c, c2, t = signup("customer"), signup("customer"), signup("technician")
    jobs = [post_job(c) for _ in range(5)]
    r = c.post("/api/jobs", json={"category": "electric", "description": "sixth", "address": "House",
                                  "lat": 23.8, "lng": 90.2, "offer_price": 100})
    assert r.json()["detail"] == "too_many_open_jobs"
    assert [accept(t, j).status_code for j in jobs[:4]] == [200, 200, 200, 409]


def test_photos(signup, post_job):
    c, thief, t = signup("customer"), signup("customer"), signup("technician")
    buf, exif = BytesIO(), Image.Exif()
    exif[0x010E] = "secret-location"
    Image.new("RGB", (3000, 2000), "red").save(buf, "JPEG", exif=exif)
    name = c.post("/api/photos", files={"file": ("a.jpg", buf.getvalue())}).json()["name"]
    assert c.post("/api/photos", files={"file": ("a.jpg", b"<script>")}).status_code == 415
    assert t.get(f"/api/photos/{name}").status_code == 404
    r = thief.post("/api/jobs", json={"category": "electric", "description": "steal it", "address": "House",
                                      "lat": 23.8, "lng": 90.2, "offer_price": 100, "photos": [name]})
    assert r.status_code == 422
    job = post_job(c, photos=[name])
    assert job["photos"] == [name]
    img = t.get(f"/api/photos/{name}")
    assert b"secret-location" not in img.content
    assert max(Image.open(BytesIO(img.content)).size) == 1600


@pytest.mark.parametrize("typed", ["+880 1712-345678", "8801712345678", "০১৭১২৩৪৫৬৭৮", "01712345678"])
def test_phone_formats(signup, typed):
    c = TestClient(app)
    body = {"role": "customer", "name": "Rahim", "phone": typed, "password": "secret1"}
    assert c.post("/api/auth/register", json=body).json()["phone"] == "01712345678"
    assert c.post("/api/auth/register", json=body).status_code == 409


def test_login_and_lockout(signup):
    phone = signup("customer").phone
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"phone": phone, "password": "secret1"}).status_code == 200
    assert c.get("/api/me").status_code == 200
    c.post("/api/auth/logout")
    assert c.get("/api/me").status_code == 401
    codes = [c.post("/api/auth/login", json={"phone": phone, "password": "nope"}).status_code for _ in range(9)]
    assert codes == [401] * 8 + [429]


@pytest.mark.parametrize("how", ["accept", "cancel"])
def test_closed_job_leaves_other_technicians_screens(signup, post_job, monkeypatch, how):
    c, t, idle = signup("customer"), signup("technician"), signup("technician")
    job = post_job(c)
    sent = []
    monkeypatch.setattr("app.notify.hub.send", lambda uid, m: sent.append((uid, m["kind"])))
    accept(t, job) if how == "accept" else c.post(f"/api/jobs/{job['id']}/cancel")
    assert (idle.get("/api/me").json()["id"], "refresh") in sent
    assert idle.get("/api/jobs/nearby").json() == []


def test_bangla_alerts_use_bangla_digits(signup, post_job):
    c, t = signup("customer"), signup("technician")
    post_job(c, offer_price=450)
    text = t.get("/api/notifications").json()[0]["text"]
    assert "৪৫০" in text["bn"] and "450" in text["en"]


def test_address_from_map_point(monkeypatch):
    import httpx

    from app import geocode

    calls = []

    def fake_get(url, params, **_):
        calls.append(params)
        if params["lat"] == 1:
            raise httpx.ConnectError("down")
        parts = {"road": "রোড ৩", "town": "সাভার", "county": "সাভার", "ISO3166-2-lvl4": "BD-C", "country": "বাংলাদেশ"}
        return httpx.Response(200, json={"address": parts}, request=httpx.Request("GET", url))

    monkeypatch.setattr(geocode.httpx, "get", fake_get)
    geocode._lookup.cache_clear()
    c = TestClient(app)  # works before signing up
    for lat in (23.85001, 23.85002):  # same spot, so only one outside call
        assert c.get(f"/api/address?lat={lat}&lng=90.26").json() == {"address": "রোড ৩, সাভার", "area": "সাভার"}
    assert len(calls) == 1
    assert c.get("/api/address?lat=1&lng=1").status_code == 503


def test_change_name_and_password(signup):
    c, other_phone = signup("customer"), TestClient(app)
    login = {"phone": c.phone, "password": "secret1"}
    other_phone.post("/api/auth/login", json=login)
    assert c.put("/api/me/name", json={"name": " Karim "}).json()["name"] == "Karim"
    r = c.put("/api/me/password", json={"current": "wrong", "new": "secret2"})
    assert (r.status_code, r.json()["detail"]) == (403, "wrong_password")
    assert c.put("/api/me/password", json={"current": "secret1", "new": "secret2"}).status_code == 204
    assert c.get("/api/me").status_code == 200  # this device stays in, others are signed out
    assert other_phone.get("/api/me").status_code == 401
    assert other_phone.post("/api/auth/login", json=login).status_code == 401
    assert other_phone.post("/api/auth/login", json={**login, "password": "secret2"}).status_code == 200


def test_technician_must_arrive_within_thirty_minutes(signup, post_job):
    c, t = signup("customer"), signup("technician")
    url = f"/api/jobs/{post_job(c)['id']}"
    assert t.post(f"{url}/accept", json={"expected_price": 300, "eta_minutes": 31}).status_code == 422
    assert t.put(f"{url}/bid", json={"price": 450, "eta_minutes": 45, "note": ""}).status_code == 422
    assert t.post(f"{url}/accept", json={"expected_price": 300, "eta_minutes": 30}).status_code == 200


def test_home_address_and_job_counts(signup, post_job):
    c, t = signup("customer"), signup("technician")
    assert c.get("/api/me").json()["home"] is None
    job = post_job(c)
    post_job(c)
    me = c.get("/api/me").json()
    assert me["home"]["address"] == "House 5, Savar"  # from the last job until they save one
    assert (me["jobs_posted"], me["jobs_done"]) == (2, 0)
    accept(t, job)
    t.post(f"/api/jobs/{job['id']}/complete")
    home = {"address": "Flat 3B, Mirpur 10", "lat": 23.8, "lng": 90.36}
    assert c.put("/api/me/home", json=home).json()["home"] == home
    post_job(c)
    me = c.get("/api/me").json()
    assert me["home"] == home and me["jobs_done"] == 1
    assert c.put("/api/me/home", json={**home, "address": "Flat 9, Mirpur 11"}).json()["home"]["address"] == "Flat 9, Mirpur 11"


def test_top_technicians_in_the_area(signup, post_job):
    c = signup("customer")
    assert c.get("/api/technicians").json() == {"address": None, "technicians": []}
    bad, unrated, good = signup("technician"), signup("technician"), signup("technician")
    far = signup("technician", lat=24.9, lng=91.8)
    unrated.put("/api/me/availability", json={"is_available": False})
    for t, stars in ((bad, 1), (good, 5)):
        job = post_job(c)
        accept(t, job)
        t.post(f"/api/jobs/{job['id']}/complete")
        c.post(f"/api/jobs/{job['id']}/review", json={"rating": stars})
    r = c.get("/api/technicians")
    seen = r.json()["technicians"]
    assert [(x["rating"], x["jobs_done"], x["is_available"]) for x in seen] == [(5, 1, True), (None, 0, False), (1, 1, True)]
    assert all(t.phone not in r.text for t in (bad, unrated, good, far))  # numbers stay private until they have the job
    c.put("/api/me/home", json={"address": "Sylhet town", "lat": 24.9, "lng": 91.8})
    assert len(c.get("/api/technicians").json()["technicians"]) == 1
    assert good.get("/api/technicians").status_code == 403


def test_profile_picture(signup, post_job):
    c, t = signup("customer"), signup("technician")

    def put(client, color, size=(600, 900)):
        buf = BytesIO()
        Image.new("RGB", size, color).save(buf, "PNG")
        return client.put("/api/me/picture", files={"file": ("me.png", buf.getvalue())})

    assert t.get("/api/me").json()["technician"]["picture"] is None
    first = put(t, "red").json()["technician"]["picture"]
    second = put(t, "blue").json()["technician"]["picture"]
    assert first != second
    assert c.get(f"/api/pictures/{first}").status_code == 404
    assert not (settings.photo_dir / first).exists()
    seen = c.get(f"/api/pictures/{second}")
    assert Image.open(BytesIO(seen.content)).size == (480, 480)
    job = post_job(c)
    bid(t, job)
    assert c.get(f"/api/jobs/{job['id']}").json()["bids"][0]["technician"]["picture"] == second
    assert c.get("/api/technicians").json()["technicians"][0]["picture"] == second
    assert t.put("/api/me/picture", files={"file": ("a.jpg", b"<script>")}).status_code == 415
    assert t.get("/api/me").json()["technician"]["picture"] == second  # a bad file leaves the old one
    face = put(c, "green").json()["picture"]
    assert t.get(f"/api/jobs/{job['id']}").json()["customer"]["picture"] == face
    assert t.get(f"/api/pictures/{face}").status_code == 200
    assert TestClient(app).get(f"/api/pictures/{second}").status_code == 401


def test_phone_push(signup, post_job, monkeypatch):
    sent = []

    class Answer:
        ok, text = True, ""

        def __init__(self, code):
            self.status_code, self.ok = code, code < 400

    class Firebase:
        def post(self, url, json, timeout):
            sent.append(json["message"])
            return Answer(404 if json["message"]["token"].startswith("gone") else 200)

    monkeypatch.setattr(notify_module, "firebase", (Firebase(), "https://fcm.test"))
    monkeypatch.setattr(notify_module, "_push_pool", SimpleNamespace(submit=lambda f, *a: f(*a)))
    c, t, t2 = signup("customer"), signup("technician"), signup("technician")
    assert TestClient(app).put("/api/push/device", json={"token": "x" * 30}).status_code == 401
    t.put("/api/push/device", json={"token": "phone" * 6})
    t.put("/api/push/device", json={"token": "gone" * 8})
    job = post_job(c)
    assert {m["token"] for m in sent} == {"phone" * 6, "gone" * 8}
    assert sent[0]["data"] == {"job_id": str(job["id"])} and "৩০০" in sent[0]["notification"]["body"]
    sent.clear()
    t2.put("/api/push/device", json={"token": "phone" * 6})  # someone else logs in on that phone
    post_job(c)
    assert [m["token"] for m in sent] == ["phone" * 6]


def test_arrival_clock(signup, post_job, monkeypatch):
    from datetime import timedelta

    from app import main
    from app.db import SessionLocal, now

    def check():
        with SessionLocal() as db:
            main.tell_late(db)

    c, a, b = signup("customer"), signup("technician"), signup("technician")
    job = post_job(c)
    url = f"/api/jobs/{job['id']}"
    for minutes, ok in ((0, False), (31, False), (7, True)):  # any minute up to half an hour
        assert (a.post(f"{url}/accept", json={"expected_price": 300, "eta_minutes": minutes}).status_code == 200) is ok
    check()
    assert "late" not in kinds(c)
    assert c.post(f"{url}/reject").json()["detail"] == "not_late"
    later = now() + timedelta(minutes=8)
    monkeypatch.setattr(main, "now", lambda: later)
    check(), check()
    assert kinds(c).count("late") == 1 and kinds(a).count("you_are_late") == 1
    assert b.post(f"{url}/reject").status_code == 403
    after = c.post(f"{url}/reject").json()
    assert (after["status"], after["technician"], after["arrival_at"]) == ("open", None, None)
    assert kinds(a)[0] == "late_rejected" and kinds(b)[0] == "new_job"
    # someone else takes it and arrives: the clock no longer matters, and nobody can back out of started work
    assert accept(b, job).status_code == 200
    assert b.post(f"{url}/arrived").json()["arrived"] is True
    later += timedelta(hours=1)
    check()
    assert kinds(c).count("late") == 1
    assert c.post(f"{url}/reject").status_code == c.post(f"{url}/cancel").status_code == b.post(f"{url}/cancel").status_code == 409


def test_live_location_only_for_the_customer_until_arrival(signup, post_job, monkeypatch):
    sent = []
    monkeypatch.setattr("app.notify.hub.send", lambda uid, m: sent.append((uid, m)))
    c, a, b = signup("customer"), signup("technician"), signup("technician")
    job = post_job(c)
    url, spot = f"/api/jobs/{job['id']}", {"lat": 23.81, "lng": 90.41}
    assert a.put(f"{url}/location", json=spot).status_code == 409  # not theirs yet
    accept(a, job)
    assert "technician_at" not in c.get(url).json()
    sent.clear()
    assert a.put(f"{url}/location", json=spot).status_code == 204
    assert b.put(f"{url}/location", json=spot).status_code == 409
    assert sent == [(c.get("/api/me").json()["id"], {"kind": "location", "job_id": job["id"], **spot})]
    assert c.get(url).json()["technician_at"]["lat"] == 23.81
    assert "technician_at" not in b.get(url).json()
    a.post(f"{url}/arrived")
    assert "technician_at" not in c.get(url).json()
    assert a.put(f"{url}/location", json=spot).status_code == 409


def test_directions(signup, post_job, monkeypatch):
    import httpx

    from app import routes

    def step(kind, modifier, name, *line):
        return {"maneuver": {"type": kind, "modifier": modifier}, "name": name, "geometry": {"coordinates": line}}

    steps = [step("depart", "right", "A", [90.1, 23.1], [90.2, 23.1]), step("turn", "slight left", "B", [90.2, 23.1], [90.2, 23.2]),
             step("arrive", "right", "B", [90.2, 23.2], [90.2, 23.2])]
    answer = {"routes": [{"distance": 1200.4, "duration": 300, "legs": [{"steps": steps}]}]}
    up = True

    def fake_get(url, **_):
        if not up:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json=answer, request=httpx.Request("GET", url))

    monkeypatch.setattr(routes.httpx, "get", fake_get)
    c, a, b = signup("customer"), signup("technician"), signup("technician")
    job = post_job(c)
    accept(a, job)
    url = f"/api/jobs/{job['id']}/route?lat=23.1&lng=90.1"
    r = a.get(url).json()
    assert r["points"][:3] == [[23.1, 90.1], [23.1, 90.2], [23.2, 90.2]] and r["distance_m"] == 1200
    assert [(x["at"], x["turn"]) for x in r["steps"]][:2] == [(0, "straight"), (1, "left")]
    assert r["steps"][2]["turn"] == "arrive" and r["points"][r["steps"][2]["at"]] == [23.2, 90.2]
    assert b.get(url).status_code == 404
    up = False
    assert a.get(url).status_code == 503
