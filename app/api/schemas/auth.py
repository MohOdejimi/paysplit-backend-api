import re
from typing import Annotated

from pydantic import BaseModel, EmailStr, Field, StringConstraints, ValidationInfo, field_validator

PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 128
PASSWORD_RULES = [
    (rf"^.{{{PASSWORD_MIN_LENGTH},{PASSWORD_MAX_LENGTH}}}$",
     f"be {PASSWORD_MIN_LENGTH}-{PASSWORD_MAX_LENGTH} characters long"),
    (r"[a-z]", "contain a lowercase letter"),
    (r"[A-Z]", "contain an uppercase letter"),
    (r"\d", "contain a digit"),
    (r"[^A-Za-z0-9]", "contain a symbol"),
]


def check_password_policy(password: str) -> str:
    unmet = [rule for pattern, rule in PASSWORD_RULES if not re.search(pattern, password, re.DOTALL)]
    if unmet:
        raise ValueError("Password must " + ", ".join(unmet))
    return password


def _check_confirmation(value: str, info: ValidationInfo, field: str) -> str:
    if field in info.data and value != info.data[field]:
        raise ValueError("Passwords do not match")
    return value


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^\d{6}$")]
AnyPassword = Annotated[str, StringConstraints(min_length=1, max_length=PASSWORD_MAX_LENGTH)]


class RegisterRequest(BaseModel):
    first_name: Name
    last_name: Name
    email: EmailStr
    password: str
    confirm_password: str

    _policy = field_validator("password")(check_password_policy)

    @field_validator("confirm_password")
    @classmethod
    def _match(cls, v: str, info: ValidationInfo) -> str:
        return _check_confirmation(v, info, "password")


class EmailRequest(BaseModel):
    email: EmailStr


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: Code


class LoginRequest(BaseModel):
    email: EmailStr
    password: AnyPassword


class RefreshRequest(BaseModel):
    refresh_token: Annotated[str, StringConstraints(min_length=1, max_length=256)]


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    code: Code
    new_password: str
    confirm_new_password: str

    _policy = field_validator("new_password")(check_password_policy)

    @field_validator("confirm_new_password")
    @classmethod
    def _match(cls, v: str, info: ValidationInfo) -> str:
        return _check_confirmation(v, info, "new_password")


class ChangePasswordRequest(BaseModel):
    current_password: AnyPassword
    new_password: str
    confirm_new_password: str

    _policy = field_validator("new_password")(check_password_policy)

    @field_validator("confirm_new_password")
    @classmethod
    def _match(cls, v: str, info: ValidationInfo) -> str:
        return _check_confirmation(v, info, "new_password")


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Access token lifetime in seconds")


class MessageResponse(BaseModel):
    message: str


class PasswordPolicyResponse(BaseModel):
    min_length: int = PASSWORD_MIN_LENGTH
    max_length: int = PASSWORD_MAX_LENGTH
    rules: list[str] = [f"Password must {rule}" for _, rule in PASSWORD_RULES]
