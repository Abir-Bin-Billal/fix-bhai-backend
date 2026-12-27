"""Who can see a job, and what they can see of it."""

from datetime import datetime
from math import asin, cos, radians, sin, sqrt

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .models import Bid, Home, Job, Review, Technician, User, Visit

# SQL conditions
EXPECTED = and_(Job.status == "assigned", Job.visit.has(Visit.arrived_at.is_(None)))  # taken, technician not there yet
BEFORE_WORK = or_(Job.status == "open", EXPECTED)


def distance_km(a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> float:
    a_lat, a_lng, b_lat, b_lng = map(radians, (a_lat, a_lng, b_lat, b_lng))
    h = sin((b_lat - a_lat) / 2) ** 2 + cos(a_lat) * cos(b_lat) * sin((b_lng - a_lng) / 2) ** 2
    return 2 * 6371 * asin(sqrt(min(1, h)))


def job_distance(job: Job, tech: Technician) -> float:
    return distance_km(job.lat, job.lng, tech.lat, tech.lng)


def matches(job: Job, tech: Technician) -> bool:
    return (job.category == "other" or job.category in tech.skills) and job_distance(job, tech) <= tech.radius_km


def technicians_for(db: Session, job: Job, skip: int | None = None) -> list[int]:
    techs = db.scalars(select(Technician).where(Technician.is_available))
    return [t.user_id for t in techs if t.user_id != skip and matches(job, t)]


def iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def picture_of(user: User) -> str | None:
    return user.picture.name if user.picture else None


def technician_card(db: Session, user: User, phone: bool = False) -> dict:
    t = user.tech
    rating, reviews = db.execute(
        select(func.avg(Review.rating), func.count()).where(Review.technician_id == user.id)
    ).one()
    done = db.scalar(select(func.count()).where(Job.technician_id == user.id, Job.status == "completed"))
    return {
        "id": user.id,
        "name": user.name,
        "phone": user.phone if phone else None,
        "picture": picture_of(user),
        "area": t.area,
        "bio": t.bio,
        "skills": t.skills,
        "experience_years": t.experience_years,
        "verified": t.verified,
        "rating": round(float(rating), 1) if rating else None,
        "reviews": reviews,
        "jobs_done": done,
    }


def home_of(db: Session, user: User) -> Home | Job | None:
    """The customer's saved address, or where they last had a job until they save one."""
    return db.get(Home, user.id) or db.scalar(
        select(Job).where(Job.customer_id == user.id).order_by(Job.id.desc()).limit(1))


def top_technicians(db: Session, place: Home | Job, limit: int = 30) -> list[dict]:
    """Technicians who travel as far as this place, best rated first.

    Every score starts as if it had three middling reviews, so a single five-star review does not beat
    a long good record, and people without ratings sit between the well and the badly rated.
    """
    sums = {tid: (total, n) for tid, total, n in db.execute(
        select(Review.technician_id, func.sum(Review.rating), func.count()).group_by(Review.technician_id))}

    def score(t: Technician) -> float:
        total, n = sums.get(t.user_id, (0, 0))
        return (total + 9) / (n + 3)

    near = [(t, distance_km(place.lat, place.lng, t.lat, t.lng)) for t in db.scalars(select(Technician))]
    near = sorted((x for x in near if x[1] <= x[0].radius_km), key=lambda x: (-score(x[0]), x[1]))
    return [{**technician_card(db, t.user), "distance_km": round(km, 1), "is_available": t.is_available}
            for t, km in near[:limit]]


def bid_view(b: Bid) -> dict:
    return {"id": b.id, "price": b.price, "eta_minutes": b.eta_minutes, "note": b.note, "status": b.status}


def job_card(job: Job, viewer: User) -> dict:
    out = {
        "id": job.id,
        "category": job.category,
        "description": job.description,
        "urgent": job.urgent,
        "address": job.address,
        "offer_price": job.offer_price,
        "final_price": job.final_price,
        "status": job.status,
        "created_at": iso(job.created_at),
        "arrival_at": iso(job.arrival_at),
        "arrived": bool(job.visit and job.visit.arrived_at),
        "photos": [p.name for p in job.photos],
        "distance_km": None,
    }
    if viewer.tech:
        out["distance_km"] = round(job_distance(job, viewer.tech), 1)
        mine = next((b for b in job.bids if b.technician_id == viewer.id), None)
        out["my_bid"] = bid_view(mine) if mine else None
    else:
        out["bid_count"] = sum(b.status == "pending" for b in job.bids)
    return out


def job_detail(db: Session, job: Job, viewer: User) -> dict:
    """While a job is open, matching technicians see the customer's phone, because the price is agreed by call.
    The customer sees a technician's phone once that technician has the job."""
    owner = viewer.id == job.customer_id
    assigned = viewer.id == job.technician_id
    out = job_card(job, viewer)
    out.update(lat=job.lat, lng=job.lng, taken=False,
               customer={"name": job.customer.name, "picture": picture_of(job.customer), "phone": None})
    out["technician"] = None
    out["review"] = {"rating": job.review.rating, "comment": job.review.comment} if job.review else None
    if owner:
        out["bids"] = [
            {**bid_view(b), "technician": technician_card(db, b.technician)} for b in job.bids if b.status == "pending"
        ]
        out["nearby_technicians"] = len(technicians_for(db, job)) if job.status == "open" else None
        if job.technician:
            out["technician"] = technician_card(db, job.technician, phone=True)
            v = job.visit
            if v and v.lat is not None:
                out["technician_at"] = {"lat": v.lat, "lng": v.lng, "seen_at": iso(v.seen_at)}
    elif assigned or job.status == "open":
        out["customer"]["phone"] = job.customer.phone
    elif job.status != "open":
        # Someone else has it now, so this technician no longer needs the address.
        out.update(taken=True, address=None, lat=None, lng=None, photos=[], final_price=None, arrival_at=None,
                   customer=None, review=None, description="", status="closed")
    return out


def visible_job(db: Session, job_id: int, viewer: User) -> Job:
    job = db.get(Job, job_id)
    if job:
        if viewer.id in (job.customer_id, job.technician_id):
            return job
        if viewer.tech and (matches(job, viewer.tech) or any(b.technician_id == viewer.id for b in job.bids)):
            return job
    raise HTTPException(404, "job_not_found")
