import asyncio
import json
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from io import BytesIO

from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from PIL import Image, ImageOps
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from . import geocode, routes
from . import schemas as s
from .categories import price_guide
from .config import settings
from .db import Base, SessionLocal, engine, get_db, now
from .jobs import (
    BEFORE_WORK, EXPECTED, home_of, job_card, job_detail, job_distance, matches, picture_of, technician_card, technicians_for, top_technicians,
    visible_job,
)
from .models import Bid, Device, Home, Job, LoginSession, Notification, Photo, Picture, Review, Technician, User, Visit
from .notify import commit_and_send, hub, notify, refresh
from .security import (
    COOKIE, DUMMY_HASH, check_password, current_user, customer, end_session, guard_login, hash_password,
    login_failed, start_session, technician, user_from_token,
)

log = logging.getLogger("fixbhai")


def tell_late(db: Session) -> None:
    """Tells both people, once, when the time to arrive has run out."""
    late = db.scalars(select(Job).join(Job.visit).where(EXPECTED, Job.arrival_at <= now(), ~Visit.late_told)).all()
    for job in late:
        job.visit.late_told = True
        notify(db, [job.customer_id], "late", job, name=job.technician.name)
        notify(db, [job.technician_id], "you_are_late", job, name=job.customer.name)
    commit_and_send(db)


async def watch_clock() -> None:
    def check():
        with SessionLocal() as db:
            tell_late(db)

    while True:
        await asyncio.sleep(10)
        try:
            await asyncio.to_thread(check)
        except Exception:
            log.exception("could not check who is late")


@asynccontextmanager
async def lifespan(_):
    Base.metadata.create_all(engine)
    hub.loop = asyncio.get_running_loop()
    watch = asyncio.create_task(watch_clock())
    yield
    watch.cancel()


app = FastAPI(title="Fix Bhai API", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")


@app.exception_handler(RequestValidationError)
async def invalid(_: Request, exc: RequestValidationError):
    """Errors are short codes; the app turns them into Bangla or English."""
    fields = [str(e["loc"][-1]) for e in exc.errors()]
    return JSONResponse({"detail": "bad_phone" if "phone" in fields else "invalid", "fields": fields}, 422)


@app.get("/api/health")
def health():
    return {"ok": True}


# ---------- accounts ----------


def me_view(db: Session, user: User) -> dict:
    out = {"id": user.id, "role": user.role, "name": user.name, "phone": user.phone, "picture": picture_of(user),
           "technician": None, "home": None}
    if user.tech:
        t = user.tech
        out["technician"] = {
            **technician_card(db, user), "lat": t.lat, "lng": t.lng, "radius_km": t.radius_km,
            "is_available": t.is_available,
        }
    else:
        home = home_of(db, user)
        out["home"] = {"address": home.address, "lat": home.lat, "lng": home.lng} if home else None
        out["jobs_posted"], out["jobs_done"] = db.execute(
            select(func.count(), func.count().filter(Job.status == "completed")).where(Job.customer_id == user.id)).one()
    return out


@app.post("/api/auth/register", status_code=201)
def register(body: s.RegisterIn, response: Response, db: Session = Depends(get_db)):
    user = User(role=body.role, name=body.name, phone=body.phone, lang=body.lang,
                password_hash=hash_password(body.password))
    if body.technician:
        user.tech = Technician(**body.technician.model_dump())
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, "phone_taken")
    start_session(db, user, response)
    return me_view(db, user)


@app.post("/api/auth/login")
def login(body: s.LoginIn, response: Response, db: Session = Depends(get_db)):
    guard_login(body.phone)
    user = db.scalar(select(User).where(User.phone == body.phone))
    if not check_password(body.password, user.password_hash if user else DUMMY_HASH) or not user:
        login_failed(body.phone)
        raise HTTPException(401, "wrong_login")
    start_session(db, user, response)
    return me_view(db, user)


@app.post("/api/auth/logout", status_code=204)
def logout(response: Response, db: Session = Depends(get_db), fixbhai_session: str | None = Cookie(None)):
    end_session(db, fixbhai_session, response)


@app.get("/api/me")
def me(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return me_view(db, user)


@app.put("/api/me/lang", status_code=204)
def set_lang(body: s.LangIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    user.lang = body.lang
    db.commit()


@app.put("/api/me/name")
def set_name(body: s.NameIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    user.name = body.name
    db.commit()
    return me_view(db, user)


@app.put("/api/me/home")
def set_home(body: s.HomeIn, db: Session = Depends(get_db), user: User = Depends(customer)):
    db.merge(Home(user_id=user.id, **body.model_dump()))
    db.commit()
    return me_view(db, user)


@app.put("/api/me/password", status_code=204)
def set_password(body: s.PasswordIn, response: Response, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    guard_login(user.phone)
    if not check_password(body.current, user.password_hash):
        login_failed(user.phone)
        raise HTTPException(403, "wrong_password")
    user.password_hash = hash_password(body.new)
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))  # signs out every other device
    start_session(db, user, response)


@app.put("/api/me/technician")
def edit_technician(body: s.TechnicianIn, db: Session = Depends(get_db), user: User = Depends(technician)):
    for k, v in body.model_dump().items():
        setattr(user.tech, k, v)
    db.commit()
    return me_view(db, user)


@app.put("/api/me/availability")
def set_availability(body: s.AvailabilityIn, db: Session = Depends(get_db), user: User = Depends(technician)):
    user.tech.is_available = body.is_available
    db.commit()
    return me_view(db, user)


@app.get("/api/technicians")
def technicians_near_me(db: Session = Depends(get_db), user: User = Depends(customer)):
    place = home_of(db, user)
    return {"address": place.address if place else None, "technicians": top_technicians(db, place) if place else []}


# ---------- photos ----------


def save_image(file: UploadFile, square: int | None = None) -> str:
    """Stores an uploaded picture as a fresh JPEG and returns its name."""
    raw = file.file.read(settings.max_photo_bytes + 1)
    if len(raw) > settings.max_photo_bytes:
        raise HTTPException(413, "photo_too_big")
    try:
        img = Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP"))
        if img.width * img.height > 60_000_000:
            raise HTTPException(413, "photo_too_big")
        img.draft("RGB", (1600, 1600))
        img = ImageOps.exif_transpose(img).convert("RGB")
        if square:  # leans towards the top, where the face is in an upright photo
            img = ImageOps.fit(img, (square, square), centering=(0.5, 0.3))
        else:
            img.thumbnail((1600, 1600))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(415, "bad_photo")
    # Saving a fresh JPEG also drops hidden data such as the GPS position.
    name = f"{secrets.token_hex(16)}.jpg"
    clean = Image.new("RGB", img.size)
    clean.paste(img)
    clean.save(settings.photo_dir / name, "JPEG", quality=80, optimize=True)
    return name


@app.put("/api/me/picture")
def set_picture(file: UploadFile, db: Session = Depends(get_db), user: User = Depends(current_user)):
    old = user.picture.name if user.picture else None
    name = save_image(file, square=480)
    if old:
        user.picture.name = name
    else:
        user.picture = Picture(name=name)
    db.commit()
    if old:
        (settings.photo_dir / old).unlink(missing_ok=True)
    return me_view(db, user)


@app.get("/api/pictures/{name}")
def get_picture(name: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not db.scalar(select(Picture).where(Picture.name == name)):
        raise HTTPException(404, "photo_not_found")
    return FileResponse(settings.photo_dir / name, headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/photos", status_code=201)
def upload_photo(file: UploadFile, db: Session = Depends(get_db), user: User = Depends(customer)):
    name = save_image(file)
    db.add(Photo(name=name, owner_id=user.id))
    db.commit()
    return {"name": name}


@app.get("/api/photos/{name}")
def get_photo(name: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    photo = db.scalar(select(Photo).where(Photo.name == name))
    if not photo:
        raise HTTPException(404, "photo_not_found")
    if photo.owner_id != user.id:
        job = visible_job(db, photo.job_id or 0, user)
        if job.status != "open" and job.technician_id != user.id:
            raise HTTPException(404, "photo_not_found")
    return FileResponse(settings.photo_dir / photo.name, headers={"Cache-Control": "private, max-age=86400"})


# ---------- jobs ----------


@app.get("/api/categories")
def categories(db: Session = Depends(get_db)):
    return price_guide(db)


@app.post("/api/jobs", status_code=201)
def create_job(body: s.JobIn, db: Session = Depends(get_db), user: User = Depends(customer)):
    open_jobs = db.scalar(select(func.count()).where(Job.customer_id == user.id, Job.status == "open"))
    if open_jobs >= settings.max_open_jobs:
        raise HTTPException(409, "too_many_open_jobs")
    photos = db.scalars(
        select(Photo).where(Photo.name.in_(body.photos), Photo.owner_id == user.id, Photo.job_id.is_(None))
    ).all()
    if len(photos) != len(set(body.photos)):
        raise HTTPException(422, "bad_photo")
    job = Job(customer_id=user.id, **body.model_dump(exclude={"photos"}))
    db.add(job)
    db.flush()
    for p in photos:
        p.job_id = job.id
    db.flush()
    notify(db, technicians_for(db, job), "new_job", job)
    commit_and_send(db)
    return job_detail(db, job, user)


@app.get("/api/address")
def find_address(lat: s.Lat, lng: s.Lng, lang: s.Lang = "bn"):
    """Open to everyone, because technicians need it while signing up."""
    try:
        return geocode.address_at(lat, lng, lang)
    except geocode.Unavailable:
        raise HTTPException(503, "address_unavailable")


CARD_LOADS = (selectinload(Job.bids), selectinload(Job.photos), selectinload(Job.visit))


@app.get("/api/jobs")
def my_jobs(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The customer's own jobs, or the jobs a technician has won."""
    mine = Job.customer_id if user.role == "customer" else Job.technician_id
    jobs = db.scalars(select(Job).where(mine == user.id).order_by(Job.id.desc()).limit(100).options(*CARD_LOADS))
    return [job_card(j, user) for j in jobs]


@app.get("/api/jobs/nearby")
def nearby_jobs(db: Session = Depends(get_db), user: User = Depends(technician)):
    q = select(Job).where(Job.status == "open", Job.category.in_([*user.tech.skills, "other"])).options(*CARD_LOADS)
    jobs = [j for j in db.scalars(q) if matches(j, user.tech)]
    jobs.sort(key=lambda j: (not j.urgent, job_distance(j, user.tech)))
    return [job_card(j, user) for j in jobs[:100]]


@app.get("/api/jobs/{job_id}")
def get_job(job_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return job_detail(db, visible_job(db, job_id, user), user)


def own_job(job_id: int, db: Session = Depends(get_db), user: User = Depends(customer)) -> Job:
    job = db.get(Job, job_id)
    if not job or job.customer_id != user.id:
        raise HTTPException(404, "job_not_found")
    return job


def change(db: Session, job: Job, *conditions, **values) -> bool:
    """Update the job only if it is still in the state we expect.

    The check and the write are one SQL statement, so of two people acting at the
    same moment exactly one succeeds.
    """
    result = db.execute(
        update(Job).where(Job.id == job.id, *conditions).values(**values).execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        db.info.pop("outbox", None)
        return False
    db.refresh(job)
    return True


def refuse(db: Session, job: Job):
    db.refresh(job)
    raise HTTPException(409, "price_changed" if job.status == "open" else "job_taken")


def assign(db: Session, job: Job, tech_id: int, price: int, eta: int, *conditions) -> None:
    """Give the job to one technician, or raise 409."""
    active = db.scalar(select(func.count()).where(Job.technician_id == tech_id, Job.status == "assigned"))
    if active >= settings.max_active_jobs:
        raise HTTPException(409, "too_many_active_jobs")
    t = now()
    if not change(db, job, Job.status == "open", *conditions, status="assigned", technician_id=tech_id,
                  final_price=price, assigned_at=t, arrival_at=t + timedelta(minutes=eta)):
        refuse(db, job)
    job.visit = Visit()
    losers = [b for b in job.bids if b.status == "pending" and b.technician_id != tech_id]
    for b in job.bids:
        if b.technician_id == tech_id:
            b.status = "accepted"
        elif b.status == "pending":
            b.status = "closed"
    notify(db, [b.technician_id for b in losers], "job_taken", job)
    refresh(db, technicians_for(db, job), job)  # it leaves everyone else's list too


@app.post("/api/jobs/{job_id}/accept")
def accept_job(job_id: int, body: s.AcceptIn, db: Session = Depends(get_db), user: User = Depends(technician)):
    """First technician to accept the customer's price gets the job."""
    job = visible_job(db, job_id, user)
    assign(db, job, user.id, body.expected_price, body.eta_minutes, Job.offer_price == body.expected_price)
    notify(db, [job.customer_id], "job_accepted", job, name=user.name, price=job.final_price)
    commit_and_send(db)
    return job_detail(db, job, user)


@app.put("/api/jobs/{job_id}/offer")
def change_offer(body: s.OfferIn, job: Job = Depends(own_job), db: Session = Depends(get_db),
                 user: User = Depends(customer)):
    if body.price == job.offer_price:
        return job_detail(db, job, user)
    if not change(db, job, Job.status == "open", offer_price=body.price):
        refuse(db, job)
    bidders = {b.technician_id for b in job.bids if b.status in ("pending", "rejected")}
    notify(db, bidders | set(technicians_for(db, job)), "offer_changed", job)
    commit_and_send(db)
    return job_detail(db, job, user)


@app.put("/api/jobs/{job_id}/bid")
def place_bid(job_id: int, body: s.BidIn, db: Session = Depends(get_db), user: User = Depends(technician)):
    job = visible_job(db, job_id, user)
    # Touching the row locks it, so a bid cannot slip in while the job is being given away.
    if not change(db, job, Job.status == "open", offer_price=Job.offer_price):
        refuse(db, job)
    bid = next((b for b in job.bids if b.technician_id == user.id), None)
    if not bid:
        bid = Bid(technician_id=user.id)
        job.bids.append(bid)
    bid.price, bid.eta_minutes, bid.note = body.price, body.eta_minutes, body.note
    bid.status, bid.created_at = "pending", now()
    notify(db, [job.customer_id], "new_bid", job, name=user.name, price=body.price)
    try:
        commit_and_send(db)
    except IntegrityError:  # double tap on the button
        raise HTTPException(409, "try_again")
    return job_detail(db, job, user)


@app.delete("/api/jobs/{job_id}/bid")
def withdraw_bid(job_id: int, db: Session = Depends(get_db), user: User = Depends(technician)):
    job = visible_job(db, job_id, user)
    done = db.execute(
        update(Bid).where(Bid.job_id == job.id, Bid.technician_id == user.id, Bid.status == "pending")
        .values(status="withdrawn")
    )
    db.commit()
    if done.rowcount:
        hub.send(job.customer_id, {"kind": "refresh", "job_id": job.id})
    db.refresh(job)
    return job_detail(db, job, user)


def pending_bid(bid_id: int, job: Job = Depends(own_job)) -> Bid:
    bid = next((b for b in job.bids if b.id == bid_id and b.status == "pending"), None)
    if not bid:
        raise HTTPException(409, "bid_gone")
    return bid


@app.post("/api/jobs/{job_id}/bids/{bid_id}/accept")
def accept_bid(body: s.BidAcceptIn, bid: Bid = Depends(pending_bid), job: Job = Depends(own_job),
               db: Session = Depends(get_db), user: User = Depends(customer)):
    tech = bid.technician
    # Claim the bid first, at the price the customer saw; it may have been revised or withdrawn.
    claimed = db.execute(
        update(Bid).where(Bid.id == bid.id, Bid.status == "pending", Bid.price == body.expected_price)
        .values(status="accepted").execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "bid_gone")
    db.refresh(bid)
    assign(db, job, tech.id, bid.price, bid.eta_minutes)
    notify(db, [tech.id], "bid_accepted", job, name=user.name, price=bid.price)
    commit_and_send(db)
    return job_detail(db, job, user)


@app.post("/api/jobs/{job_id}/bids/{bid_id}/reject")
def reject_bid(bid: Bid = Depends(pending_bid), job: Job = Depends(own_job), db: Session = Depends(get_db),
               user: User = Depends(customer)):
    bid.status = "rejected"
    notify(db, [bid.technician_id], "bid_rejected", job, name=user.name, price=bid.price)
    commit_and_send(db)
    return job_detail(db, job, user)


def taken_job(job_id: int, db: Session = Depends(get_db), user: User = Depends(technician)) -> Job:
    """A job this technician has in hand."""
    job = visible_job(db, job_id, user)
    if job.technician_id != user.id or job.status != "assigned":
        raise HTTPException(409, "wrong_step")
    return job


@app.put("/api/jobs/{job_id}/location", status_code=204)
def set_location(body: s.PointIn, job: Job = Depends(taken_job), db: Session = Depends(get_db)):
    """Where the technician is now. Only this customer sees it, and only until the technician arrives."""
    moved = db.execute(update(Visit).where(Visit.job_id == job.id, Visit.arrived_at.is_(None))
                       .values(lat=body.lat, lng=body.lng, seen_at=now()))
    db.commit()
    if not moved.rowcount:
        raise HTTPException(409, "wrong_step")
    hub.send(job.customer_id, {"kind": "location", "job_id": job.id, "lat": body.lat, "lng": body.lng})


@app.post("/api/jobs/{job_id}/arrived")
def arrived(job: Job = Depends(taken_job), db: Session = Depends(get_db), user: User = Depends(technician)):
    """Stops the clock and forgets where the technician was."""
    if job.visit.arrived_at is None:
        job.visit.arrived_at = now()
        job.visit.lat = job.visit.lng = job.visit.seen_at = None
        notify(db, [job.customer_id], "arrived", job, name=user.name)
        commit_and_send(db)
    return job_detail(db, job, user)


@app.post("/api/jobs/{job_id}/complete")
def complete(job: Job = Depends(taken_job), db: Session = Depends(get_db), user: User = Depends(technician)):
    if not change(db, job, Job.technician_id == user.id, Job.status == "assigned", status="completed", completed_at=now()):
        raise HTTPException(409, "wrong_step")
    job.visit.lat = job.visit.lng = job.visit.seen_at = None
    notify(db, [job.customer_id], "completed", job, name=user.name)
    commit_and_send(db)
    return job_detail(db, job, user)


@app.get("/api/jobs/{job_id}/route")
def route_to_job(job_id: int, lat: s.Lat, lng: s.Lng, db: Session = Depends(get_db), user: User = Depends(technician)):
    job = visible_job(db, job_id, user)
    if job.status != "open" and (job.status != "assigned" or job.technician_id != user.id):
        raise HTTPException(404, "job_not_found")
    to = job.lat, job.lng
    db.close()  # don't hold a database connection while the other server thinks
    try:
        return routes.between(lat, lng, *to)
    except routes.Unavailable:
        raise HTTPException(503, "route_unavailable")


def release(db: Session, job: Job, *conditions) -> bool:
    """Takes the job from its technician and opens it to the others again."""
    tech_id = job.technician_id
    if not change(db, job, Job.technician_id == tech_id, EXPECTED, *conditions, status="open", technician_id=None,
                  final_price=None, assigned_at=None, arrival_at=None):
        return False
    job.visit = None
    for b in job.bids:
        if b.technician_id == tech_id:
            b.status = "withdrawn"
    notify(db, technicians_for(db, job, skip=tech_id), "new_job", job)
    return True


@app.post("/api/jobs/{job_id}/reject")
def reject_late(job: Job = Depends(own_job), db: Session = Depends(get_db), user: User = Depends(customer)):
    """The time is up and the technician isn't there."""
    tech_id = job.technician_id
    if not tech_id or not release(db, job, Job.arrival_at <= now()):
        raise HTTPException(409, "not_late")
    notify(db, [tech_id], "late_rejected", job, name=user.name)
    commit_and_send(db)
    return job_detail(db, job, user)


@app.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Customer: ends the job. Technician: hands it back so others can take it."""
    job = visible_job(db, job_id, user)
    if user.id == job.customer_id:
        if not change(db, job, BEFORE_WORK, status="cancelled"):
            raise HTTPException(409, "too_late_to_cancel")
        told = {b.technician_id for b in job.bids if b.status == "pending"}
        for b in job.bids:
            if b.status == "pending":
                b.status = "closed"
        if job.technician_id:
            told.add(job.technician_id)
        notify(db, told, "customer_cancelled", job, name=user.name)
        refresh(db, technicians_for(db, job), job)
    else:
        if job.technician_id != user.id or not release(db, job):
            raise HTTPException(409, "too_late_to_cancel")
        notify(db, [job.customer_id], "technician_left", job, name=user.name)
    commit_and_send(db)
    return job_detail(db, job, user)


@app.post("/api/jobs/{job_id}/review", status_code=201)
def review(body: s.ReviewIn, job: Job = Depends(own_job), db: Session = Depends(get_db),
           user: User = Depends(customer)):
    if job.status != "completed":
        raise HTTPException(409, "not_finished")
    if job.review:
        raise HTTPException(409, "already_reviewed")
    job.review = Review(technician_id=job.technician_id, **body.model_dump())
    notify(db, [job.technician_id], "reviewed", job, name=user.name, rating=body.rating)
    try:
        commit_and_send(db)
    except IntegrityError:
        raise HTTPException(409, "already_reviewed")
    return job_detail(db, job, user)


# ---------- notifications ----------


@app.get("/api/notifications")
def notifications(db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.scalars(
        select(Notification).where(Notification.user_id == user.id).order_by(Notification.id.desc()).limit(50)
    )
    return [{"id": n.id, "kind": n.kind, "job_id": n.job_id, "text": n.text, "read": n.read,
             "created_at": n.created_at.isoformat()} for n in rows]


@app.post("/api/notifications/read", status_code=204)
def mark_read(db: Session = Depends(get_db), user: User = Depends(current_user)):
    db.execute(update(Notification).where(Notification.user_id == user.id, ~Notification.read).values(read=True))
    db.commit()


def _user_id(token: str | None) -> int:
    with SessionLocal() as db:
        return user_from_token(db, token).id


@app.get("/api/events")
async def events(request: Request):
    # Looks the user up in its own short session: a dependency would hold a database
    # connection for as long as the page stays open.
    uid = await asyncio.to_thread(_user_id, request.cookies.get(COOKIE))

    async def stream():
        q = hub.join(uid)
        try:
            yield "retry: 3000\nevent: ready\ndata: {}\n\n"
            while True:
                try:
                    message = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(message)}\n\n"
                except asyncio.TimeoutError:
                    yield ": still here\n\n"
        finally:
            hub.leave(uid, q)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@app.put("/api/push/device", status_code=204)
def push_device(body: s.DeviceIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """The phone app. A phone belongs to whoever logged in last."""
    db.merge(Device(token=body.token, user_id=user.id))
    db.commit()
