import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

from .categories import CATEGORIES

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


def _phone(v: str) -> str:
    """Bangladeshi mobile numbers, stored as 01XXXXXXXXX."""
    digits = re.sub(r"[^0-9]", "", v.translate(_BN_DIGITS))
    digits = re.sub(r"^(00)?880?(?=1)", "0", digits)
    if not re.fullmatch(r"01[3-9]\d{8}", digits):
        raise ValueError("bad_phone")
    return digits


def _category(v: str) -> str:
    if v not in CATEGORIES:
        raise ValueError("bad_category")
    return v


def text(low: int, high: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=low, max_length=high)]


Phone = Annotated[str, Field(max_length=30), AfterValidator(_phone)]
Category = Annotated[str, AfterValidator(_category)]
Price = Annotated[int, Field(ge=20, le=500_000)]
MAX_ETA = 30  # minutes: a technician must arrive within half an hour
Eta = Annotated[int, Field(ge=1, le=MAX_ETA)]
Lat = Annotated[float, Field(ge=-90, le=90)]
Lng = Annotated[float, Field(ge=-180, le=180)]
Lang = Literal["bn", "en"]
Skills = Annotated[list[Category], Field(min_length=1, max_length=len(CATEGORIES))]


class TechnicianIn(BaseModel):
    skills: Skills
    area: text(2, 120)
    lat: Lat
    lng: Lng
    radius_km: int = Field(10, ge=1, le=50)
    experience_years: int = Field(0, ge=0, le=70)
    bio: text(0, 500) = ""


class RegisterIn(BaseModel):
    role: Literal["customer", "technician"]
    name: text(2, 80)
    phone: Phone
    password: str = Field(min_length=6, max_length=128)
    lang: Lang = "bn"
    technician: TechnicianIn | None = None

    @model_validator(mode="after")
    def _profile(self):
        if (self.role == "technician") != (self.technician is not None):
            raise ValueError("technician profile must match role")
        return self


class LoginIn(BaseModel):
    phone: Phone
    password: str = Field(max_length=128)


class NameIn(BaseModel):
    name: text(2, 80)


class HomeIn(BaseModel):
    address: text(5, 300)
    lat: Lat
    lng: Lng


class PasswordIn(BaseModel):
    current: str = Field(max_length=128)
    new: str = Field(min_length=6, max_length=128)


class AvailabilityIn(BaseModel):
    is_available: bool


class LangIn(BaseModel):
    lang: Lang


class JobIn(BaseModel):
    category: Category
    description: text(5, 1500)
    urgent: bool = False
    address: text(5, 300)
    lat: Lat
    lng: Lng
    offer_price: Price
    photos: list[str] = Field([], max_length=4)


class OfferIn(BaseModel):
    price: Price


class AcceptIn(BaseModel):
    expected_price: Price
    eta_minutes: Eta


class BidIn(BaseModel):
    price: Price
    eta_minutes: Eta
    note: text(0, 300) = ""


class BidAcceptIn(BaseModel):
    expected_price: Price


class PointIn(BaseModel):
    lat: Lat
    lng: Lng


class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: text(0, 500) = ""


class DeviceIn(BaseModel):
    token: str = Field(min_length=20, max_length=500)
