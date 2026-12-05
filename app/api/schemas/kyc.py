import base64
import binascii
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from app.db.base import utcnow
from app.domain.kyc import ID_NUMBER_LENGTHS, KycIdType

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100,
                                        pattern=r"^[A-Za-zÀ-ÖØ-öø-ÿ' .\-]+$")]

MAX_IMAGE_BYTES = 2 * 1024 * 1024


class KycIdentityRequest(BaseModel):
    id_type: Literal["NIN", "BVN"]
    id_number: Annotated[str, StringConstraints(strip_whitespace=True)]
    first_name: Name
    last_name: Name
    date_of_birth: date
    consent: bool

    def __repr__(self) -> str:
        return f"KycIdentityRequest(id_type={self.id_type!r}, id_number='***')"

    __str__ = __repr__

    @model_validator(mode="after")
    def _validate(self) -> "KycIdentityRequest":
        lengths = ID_NUMBER_LENGTHS[KycIdType(self.id_type)]
        if not (self.id_number.isascii() and self.id_number.isdigit() and len(self.id_number) in lengths):
            raise ValueError(f"id_number must be {' or '.join(map(str, lengths))} digits for {self.id_type}")
        if not self.consent:
            raise ValueError("You must consent to identity verification")
        today = utcnow().date()
        age = today.year - self.date_of_birth.year - (
            (today.month, today.day) < (self.date_of_birth.month, self.date_of_birth.day)
        )
        if age < 18 or age > 120:
            raise ValueError("date_of_birth must be for someone aged 18 or over")
        return self


def validate_jpeg(data: bytes) -> bytes:
    if not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("Images must be JPEGs")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Each image must be 2 MB or smaller")
    return data


def _decode_jpeg(value: str) -> bytes:
    if value.startswith("data:"):
        value = value.split(",", 1)[-1]
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Images must be base64-encoded JPEGs")
    return validate_jpeg(data)


class KycLivenessRequest(BaseModel):
    selfie_image: str
    liveness_images: Annotated[list[str], Field(min_length=1, max_length=8)]

    def decoded(self) -> tuple[bytes, list[bytes]]:
        return _decode_jpeg(self.selfie_image), [_decode_jpeg(i) for i in self.liveness_images]

    @field_validator("selfie_image")
    @classmethod
    def _selfie(cls, value: str) -> str:
        _decode_jpeg(value)
        return value

    @field_validator("liveness_images")
    @classmethod
    def _frames(cls, value: list[str]) -> list[str]:
        for frame in value:
            _decode_jpeg(frame)
        return value


class KycLimitsResponse(BaseModel):
    tier: int
    per_transfer_limit_kobo: int
    daily_limit_kobo: int


class KycStatusResponse(BaseModel):
    status: str
    next_action: str | None
    provider: str | None = None
    id_type: str | None = None
    id_number_masked: str | None = None
    reason: str | None = None
    submitted_at: datetime | None = None
    decided_at: datetime | None = None
    attempts_remaining: int
    limits: KycLimitsResponse
