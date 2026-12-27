from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, UTCDateTime, now


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(String(12))  # customer | technician
    name: Mapped[str] = mapped_column(String(80))
    phone: Mapped[str] = mapped_column(String(15), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    lang: Mapped[str] = mapped_column(String(2), default="bn")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    tech: Mapped["Technician | None"] = relationship(back_populates="user", uselist=False)
    picture: Mapped["Picture | None"] = relationship(uselist=False)


class Home(Base):
    """A customer's saved address."""

    __tablename__ = "homes"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    address: Mapped[str] = mapped_column(String(300))
    lat: Mapped[float]
    lng: Mapped[float]


class Technician(Base):
    __tablename__ = "technicians"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    skills: Mapped[list] = mapped_column(JSON, default=list)
    bio: Mapped[str] = mapped_column(Text, default="")
    experience_years: Mapped[int] = mapped_column(default=0)
    area: Mapped[str] = mapped_column(String(120), default="")
    lat: Mapped[float]
    lng: Mapped[float]
    radius_km: Mapped[int] = mapped_column(default=10)
    is_available: Mapped[bool] = mapped_column(default=True)
    verified: Mapped[bool] = mapped_column(default=False)
    user: Mapped[User] = relationship(back_populates="tech")


class Picture(Base):
    """Someone's profile picture."""

    __tablename__ = "profile_pictures"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)


class LoginSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (Index("ix_jobs_status_category", "status", "category"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    technician_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    category: Mapped[str] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(Text)
    urgent: Mapped[bool] = mapped_column(default=False)
    address: Mapped[str] = mapped_column(String(300))
    lat: Mapped[float]
    lng: Mapped[float]
    offer_price: Mapped[int]
    final_price: Mapped[int | None]
    # open > assigned > completed, or cancelled
    status: Mapped[str] = mapped_column(String(12), default="open")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    assigned_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    arrival_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    customer: Mapped[User] = relationship(foreign_keys=[customer_id])
    technician: Mapped[User | None] = relationship(foreign_keys=[technician_id])
    bids: Mapped[list["Bid"]] = relationship(back_populates="job", order_by="Bid.price")
    photos: Mapped[list["Photo"]] = relationship(order_by="Photo.id")
    review: Mapped["Review | None"] = relationship(uselist=False)
    visit: Mapped["Visit | None"] = relationship(uselist=False, cascade="all, delete-orphan")


class Visit(Base):
    """The technician's trip to a job. It exists from the moment the job is theirs until they give it up."""

    __tablename__ = "visits"
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    lat: Mapped[float | None]
    lng: Mapped[float | None]
    seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    arrived_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    late_told: Mapped[bool] = mapped_column(default=False)


class Bid(Base):
    """A technician's counter-price. One per technician per job; re-bidding updates it."""

    __tablename__ = "bids"
    __table_args__ = (UniqueConstraint("job_id", "technician_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    technician_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    price: Mapped[int]
    eta_minutes: Mapped[int]
    note: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(10), default="pending")  # accepted | rejected | withdrawn | closed
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)
    job: Mapped[Job] = relationship(back_populates="bids")
    technician: Mapped[User] = relationship()


class Photo(Base):
    __tablename__ = "photos"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), index=True)


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (CheckConstraint("rating BETWEEN 1 AND 5"),)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), primary_key=True)
    technician_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    rating: Mapped[int]
    comment: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    kind: Mapped[str] = mapped_column(String(20))
    text: Mapped[dict] = mapped_column(JSON)  # {"bn": ..., "en": ...}
    read: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=now)


class Device(Base):
    """A phone with the app, as Firebase knows it."""

    __tablename__ = "devices"
    token: Mapped[str] = mapped_column(String(500), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
