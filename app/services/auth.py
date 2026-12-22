import hashlib
import hmac
import random
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.errors import DomainError, Unauthorized
from app.geo import CITY_CENTERS, normalize_city
from app.guardrails import normalize_allergens, normalize_diet
from app.models import ApiToken, User

_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    _, salt_hex, digest_hex = stored.split("$")
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), **_SCRYPT)
    return hmac.compare_digest(digest.hex(), digest_hex)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(s: Session, user: User, kind: str, ttl_days: int | None = config.TOKEN_TTL_DAYS) -> str:
    token = f"tg_{secrets.token_urlsafe(32)}"
    expires = datetime.now(timezone.utc) + timedelta(days=ttl_days) if ttl_days else None
    s.add(ApiToken(user_id=user.id, token_hash=_hash_token(token), kind=kind, expires_at=expires))
    s.flush()
    return token


def user_for_token(s: Session, token: str | None) -> User:
    if not token:
        raise Unauthorized()
    row = s.scalar(select(ApiToken).where(ApiToken.token_hash == _hash_token(token)))
    if row is None or row.revoked:
        raise Unauthorized()
    if row.expires_at is not None:
        expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
        if expires < datetime.now(timezone.utc):
            raise Unauthorized("Token expired")
    user = s.get(User, row.user_id)
    if user is None:
        raise Unauthorized()
    return user


def bearer_from_header(value: str | None) -> str | None:
    if not value:
        return None
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def revoke_token(s: Session, token: str) -> None:
    row = s.scalar(select(ApiToken).where(ApiToken.token_hash == _hash_token(token)))
    if row:
        row.revoked = True


def _validated_profile(diet: str, allergens: list[str] | None, city: str, budget: int | None) -> dict:
    try:
        city_n = normalize_city(city)
        diet_n = normalize_diet(diet)
    except ValueError as e:
        raise DomainError("INVALID_PROFILE", str(e)) from e
    if budget is not None and budget <= 0:
        raise DomainError("INVALID_PROFILE", "budget must be positive")
    return {
        "diet": diet_n,
        "allergens": normalize_allergens(allergens),
        "city": city_n,
        "budget": budget or config.DEFAULT_BUDGET,
    }


def _default_location(city: str) -> tuple[float, float, str]:
    lat, lng = CITY_CENTERS[city]
    return lat, lng, f"Twiggy test address, central {city}"


def create_user(s: Session, *, email: str | None, password: str | None, name: str, diet: str,
                allergens: list[str] | None, city: str, budget: int | None, address: str | None = None,
                lat: float | None = None, lng: float | None = None, is_eval: bool = False) -> User:
    profile = _validated_profile(diet, allergens, city, budget)
    if email:
        email = email.strip().lower()
        if s.scalar(select(User).where(User.email == email)):
            raise DomainError("EMAIL_TAKEN", "An account with this email already exists", status_code=409)
    if password is not None and len(password) < 8:
        raise DomainError("WEAK_PASSWORD", "Password must be at least 8 characters")
    d_lat, d_lng, d_addr = _default_location(profile["city"])
    user = User(
        email=email,
        password_hash=hash_password(password) if password else None,
        name=name or "Twiggy user",
        is_eval=is_eval,
        address=address or d_addr,
        lat=lat if lat is not None else d_lat,
        lng=lng if lng is not None else d_lng,
        **profile,
    )
    s.add(user)
    s.flush()
    return user


def create_eval_user(s: Session, diet: str, allergens: list[str] | None, city: str | None,
                     budget: int | None) -> tuple[User, str]:
    city = city or random.choice(list(CITY_CENTERS))
    user = create_user(s, email=None, password=None, name="Eval user", diet=diet, allergens=allergens,
                       city=city, budget=budget, is_eval=True)
    return user, issue_token(s, user, "eval", ttl_days=7)


def login(s: Session, email: str, password: str) -> tuple[User, str]:
    user = s.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or not verify_password(password, user.password_hash):
        raise DomainError("INVALID_CREDENTIALS", "Wrong email or password", status_code=401)
    return user, issue_token(s, user, "session")


def update_profile(s: Session, user: User, **fields) -> User:
    if any(k in fields for k in ("diet", "allergens", "city", "budget")):
        profile = _validated_profile(
            fields.get("diet", user.diet),
            fields.get("allergens", user.allergens),
            fields.get("city", user.city),
            fields.get("budget", user.budget),
        )
        if profile["city"] != user.city and fields.get("lat") is None:
            fields["lat"], fields["lng"], default_addr = _default_location(profile["city"])
            fields.setdefault("address", default_addr)
        fields.update(profile)
    for key in ("name", "address", "lat", "lng", "diet", "allergens", "city", "budget"):
        if key in fields and fields[key] is not None:
            setattr(user, key, fields[key])
    s.flush()
    return user
