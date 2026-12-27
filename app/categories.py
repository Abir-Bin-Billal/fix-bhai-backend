"""Problem types and their starting price guides, in taka.

The guide prices are placeholders to edit for your area. Once a category has
MIN_JOBS completed jobs, the real prices people paid are used instead.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Job

MIN_JOBS = 10

# key: (Bangla, English, low, high)
CATEGORIES = {
    "electric": ("বিদ্যুৎ", "Electricity", 200, 600),
    "plumbing": ("পানির লাইন", "Water line", 250, 800),
    "appliance": ("ফ্যান, টিভি, মেশিন", "Fan, TV, machines", 300, 1000),
    "cooling": ("ফ্রিজ ও এসি", "Fridge and AC", 500, 2000),
    "gas": ("চুলা ও গ্যাস", "Stove and gas", 200, 700),
    "carpentry": ("কাঠের কাজ", "Woodwork", 300, 1200),
    "paint": ("রং", "Painting", 500, 3000),
    "masonry": ("দেয়াল, ছাদ, টিন", "Wall, roof, tin", 500, 3000),
    "other": ("অন্য কিছু", "Something else", 200, 1000),
}


def price_guide(db: Session) -> list[dict]:
    out = []
    for key, (bn, en, low, high) in CATEGORIES.items():
        paid = sorted(
            db.scalars(
                select(Job.final_price)
                .where(Job.status == "completed", Job.category == key)
                .order_by(Job.id.desc())
                .limit(200)
            )
        )
        from_jobs = len(paid) >= MIN_JOBS
        if from_jobs:
            low, high = paid[len(paid) // 4], paid[len(paid) * 3 // 4]
        out.append({"key": key, "bn": bn, "en": en, "low": low, "high": high, "from_jobs": from_jobs})
    return out
