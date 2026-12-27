"""Three ways a message reaches someone: the saved list, the open app (SSE), and
Firebase push for when the app is closed.

The live hub is in memory, so run ONE server process. To scale to several, replace
Hub with Redis pub/sub.
"""

import asyncio
import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select
from sqlalchemy.orm import Session

from .categories import CATEGORIES
from .config import settings
from .db import SessionLocal
from .models import Device, Job, Notification, User

log = logging.getLogger("fixbhai")

TEXTS = {
    "new_job": ("কাছেই {bn} সমস্যা। অফার {price} টাকা।", "New job near you: {en}. Offer: {price} taka."),
    "offer_changed": ("{bn} কাজের অফার এখন {price} টাকা।", "The offer is now {price} taka for this job: {en}."),
    "job_accepted": ("{name} {price} টাকায় আপনার কাজ নিয়েছেন।", "{name} took your job for {price} taka."),
    "new_bid": ("{name} {price} টাকায় কাজটি করার অনুরোধ পাঠিয়েছেন।", "{name} sent a request to do the job for {price} taka."),
    "bid_accepted": (
        "{name} আপনার {price} টাকার দাম মেনে নিয়েছেন। কাজটি আপনার।",
        "{name} agreed to your price of {price} taka. The job is yours.",
    ),
    "bid_rejected": ("{name} আপনার {price} টাকার দাম মানেননি।", "{name} turned down your price of {price} taka."),
    "job_taken": ("{bn} কাজটি অন্য একজন নিয়েছেন।", "Someone else took this job: {en}."),
    "arrived": ("{name} পৌঁছে গেছেন।", "{name} has arrived."),
    "late": (
        "সময় শেষ, {name} এখনো পৌঁছাননি। শেষবার ফোন করে নিশ্চিত হোন।",
        "Time is up and {name} hasn't arrived. Call one last time to make sure.",
    ),
    "you_are_late": (
        "আপনার পৌঁছানোর সময় শেষ। {name} এখন কাজটি ফিরিয়ে নিতে পারেন।",
        "Your time to arrive is over. {name} can now take the job back.",
    ),
    "late_rejected": ("সময়মতো না পৌঁছানোয় {name} কাজটি ফিরিয়ে নিয়েছেন।", "{name} took the job back because you didn't arrive in time."),
    "completed": ("{bn} কাজ শেষ হয়েছে।", "Job finished: {en}."),
    "customer_cancelled": ("{name} কাজটি বাতিল করেছেন।", "{name} cancelled the job."),
    "technician_left": (
        "{name} আসতে পারছেন না। আপনার কাজ আবার সবার কাছে পাঠানো হয়েছে।",
        "{name} can't come. Your job is open to technicians again.",
    ),
    "reviewed": ("{name} আপনাকে {rating} তারা দিয়েছেন।", "{name} gave you {rating} stars."),
}


BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")


class Hub:
    def __init__(self):
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queues: dict[int, set[asyncio.Queue]] = defaultdict(set)

    def join(self, user_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self.queues[user_id].add(q)
        return q

    def leave(self, user_id: int, q: asyncio.Queue) -> None:
        self.queues[user_id].discard(q)
        if not self.queues[user_id]:
            del self.queues[user_id]

    def _put(self, user_id: int, message: dict) -> None:
        for q in self.queues.get(user_id, ()):
            if not q.full():
                q.put_nowait(message)

    def send(self, user_id: int, message: dict) -> None:
        """Safe to call from the worker threads that run normal endpoints."""
        if self.loop:
            self.loop.call_soon_threadsafe(self._put, user_id, message)


hub = Hub()
_push_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="push")


def notify(db: Session, user_ids, kind: str, job: Job, **values) -> None:
    """Queue a message. Nothing leaves until commit_and_send()."""
    bn, en = CATEGORIES[job.category][:2]
    values = {"bn": bn, "en": en, "price": job.offer_price, **values}
    bn_values = {k: str(v).translate(BN_DIGITS) if isinstance(v, int) else v for k, v in values.items()}
    text = {"bn": TEXTS[kind][0].format(**bn_values), "en": TEXTS[kind][1].format(**values)}
    for uid in user_ids:
        n = Notification(user_id=uid, job_id=job.id, kind=kind, text=text)
        db.add(n)
        db.info.setdefault("outbox", []).append(n)


def refresh(db: Session, user_ids, job: Job) -> None:
    """Quietly update open screens, with no message. Also waits for commit_and_send()."""
    db.info.setdefault("refresh", []).extend((uid, job.id) for uid in user_ids)


def commit_and_send(db: Session) -> None:
    outbox = db.info.pop("outbox", [])
    quiet = db.info.pop("refresh", [])
    db.commit()
    for uid, job_id in quiet:
        hub.send(uid, {"kind": "refresh", "job_id": job_id})
    for n in outbox:
        hub.send(n.user_id, {"id": n.id, "kind": n.kind, "job_id": n.job_id, "text": n.text})
        if firebase:
            _push_pool.submit(_push, n.user_id, n.job_id, n.text)


# ---------- push (Firebase) ----------


def _load_firebase():
    """The service account file from the Firebase console, saved as data/firebase.json. Without it, no push."""
    path = settings.data_dir / "firebase.json"
    if not path.exists():
        return None
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.service_account import Credentials

    creds = Credentials.from_service_account_file(
        str(path), scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    return AuthorizedSession(creds), f"https://fcm.googleapis.com/v1/projects/{creds.project_id}/messages:send"


firebase = _load_firebase()


def _push(user_id: int, job_id: int, text: dict) -> None:
    session, url = firebase
    try:
        with SessionLocal() as db:
            lang = db.get(User, user_id).lang
            for d in db.scalars(select(Device).where(Device.user_id == user_id)).all():
                r = session.post(url, timeout=10, json={"message": {
                    "token": d.token,
                    "notification": {"title": "ফিক্স ভাই" if lang == "bn" else "Fix Bhai", "body": text[lang]},
                    "data": {"job_id": str(job_id)},
                    "android": {"priority": "HIGH", "ttl": "3600s",
                                "notification": {"channel_id": "jobs", "tag": f"job-{job_id}"}},
                    "apns": {"payload": {"aps": {"sound": "default"}}},
                }})
                if r.status_code == 404:  # the app was removed or logged out
                    db.delete(d)
                    db.commit()
                elif not r.ok:
                    log.warning("push failed: %s %s", r.status_code, r.text[:300])
    except Exception:
        log.exception("push failed")
