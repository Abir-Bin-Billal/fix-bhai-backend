"""Owner's commands.

    python -m app.manage verify 01712345678      mark a technician as checked by you
    python -m app.manage unverify 01712345678
    python -m app.manage password 01712345678    set a new password for someone who forgot it
    python -m app.manage demo                    add sample accounts (development only)
"""

import getpass
import sys

from sqlalchemy import delete, select

from .db import Base, SessionLocal, engine
from .models import LoginSession, Technician, User
from .schemas import _phone
from .security import hash_password

# Around Savar, Dhaka. Password for all: demo1234
DEMO = [
    ("customer", "রহিমা বেগম", "01700000001", None),
    ("technician", "করিম মিয়া", "01800000001", dict(
        skills=["electric", "appliance"], bio="ঘরের ওয়্যারিং, ফ্যান, মিটার ও সুইচ।", experience_years=12,
        area="সাভার বাজার", lat=23.8583, lng=90.2667, verified=True)),
    ("technician", "জাহাঙ্গীর আলম", "01800000002", dict(
        skills=["plumbing", "electric", "gas"], bio="মোটর, পানির লাইন ও চুলার কাজ।", experience_years=7,
        area="হেমায়েতপুর", lat=23.8000, lng=90.2700)),
]


def main(args: list[str]) -> None:
    Base.metadata.create_all(engine)
    if not args or args[0] not in ("verify", "unverify", "password", "demo"):
        sys.exit(__doc__)
    with SessionLocal() as db:
        if args[0] == "demo":
            for role, name, phone, tech in DEMO:
                if not db.scalar(select(User).where(User.phone == phone)):
                    user = User(role=role, name=name, phone=phone, password_hash=hash_password("demo1234"))
                    user.tech = Technician(**tech) if tech else None
                    db.add(user)
                print(role, phone, "demo1234")
        else:
            if len(args) != 2:
                sys.exit(__doc__)
            user = db.scalar(select(User).where(User.phone == _phone(args[1])))
            if not user:
                sys.exit("No account with that number.")
            if args[0] == "password":
                new = getpass.getpass("New password: ")
                if len(new) < 6:
                    sys.exit("Use at least 6 characters.")
                user.password_hash = hash_password(new)
                db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
            elif not user.tech:
                sys.exit("That account is not a technician.")
            else:
                user.tech.verified = args[0] == "verify"
            print("Done:", user.name)
        db.commit()


if __name__ == "__main__":
    main(sys.argv[1:])
