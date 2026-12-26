import hashlib
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import DomainError, NotFound, Unauthorized
from app.models import GroupMember, GroupOrder, User
from app.schemas import CartOut, SearchResult
from app.services import cart, catalog


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_group(s: Session, host: User) -> GroupOrder:
    existing = s.scalar(select(GroupOrder).where(GroupOrder.host_user_id == host.id, GroupOrder.open.is_(True))
                        .order_by(GroupOrder.id.desc()))
    if existing:
        return existing
    group = GroupOrder(code=secrets.token_urlsafe(6)[:8], host_user_id=host.id)
    s.add(group)
    s.flush()
    return group


def close_group(s: Session, host: User) -> None:
    for group in s.scalars(select(GroupOrder).where(GroupOrder.host_user_id == host.id, GroupOrder.open.is_(True))):
        group.open = False


def get_open(s: Session, code: str) -> GroupOrder:
    group = s.scalar(select(GroupOrder).where(GroupOrder.code == code))
    if group is None or not group.open:
        raise NotFound("Group order", code)
    return group


def join(s: Session, code: str, name: str) -> tuple[GroupOrder, str]:
    name = name.strip()[:80]
    if len(name) < 1:
        raise DomainError("INVALID_NAME", "Enter your name to join")
    group = get_open(s, code)
    token = f"gm_{secrets.token_urlsafe(24)}"
    s.add(GroupMember(group_id=group.id, name=name, token_hash=_hash(token)))
    s.flush()
    return group, token


def member_for(s: Session, code: str, token: str | None) -> tuple[GroupOrder, GroupMember, User]:
    if not token:
        raise Unauthorized("Join the group link first")
    group = get_open(s, code)
    member = s.scalar(select(GroupMember).where(GroupMember.token_hash == _hash(token), GroupMember.group_id == group.id))
    if member is None:
        raise Unauthorized("This group link is not valid for you")
    host = s.get(User, group.host_user_id)
    if host is None:
        raise NotFound("Group order", code)
    return group, member, host


def group_view(s: Session, group: GroupOrder, host: User, member_name: str | None = None) -> dict:
    members = list(s.scalars(select(GroupMember).where(GroupMember.group_id == group.id).order_by(GroupMember.id)))
    return {
        "code": group.code,
        "host_name": host.name,
        "city": host.city,
        "diet": host.diet,
        "allergens": list(host.allergens or []),
        "you": member_name,
        "members": [m.name for m in members],
        "cart": cart.cart_out(s, host).model_dump(),
        "share_path": f"/group/{group.code}",
    }


def search_for_group(s: Session, host: User, query: str | None) -> SearchResult:
    return catalog.search_restaurants(s, host, query=query, limit=8)


def add_for_member(s: Session, host: User, member: GroupMember, dish_id: str, quantity: int) -> CartOut:
    # The order is delivered to the host, so the host's diet and allergens still apply.
    return cart.add_to_cart(s, host, dish_id, quantity, added_by=member.name)
