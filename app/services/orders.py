import secrets
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import config
from app.errors import DomainError, NotFound
from app.events import bus
from app.models import Dish, Order, OrderEvent, OrderItem, OrderPreview, Restaurant, User, utcnow
from app.schemas import CartLine, OrderOut, OrderSummary, PreviewOut, ProfileOut, TimelineEntry, UsualOrder
from app.services.cart import cart_out, ensure_dish_safe, ensure_orderable, get_or_create_cart

LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
TERMINAL = {"DELIVERED", "CANCELLED"}
CANCELLABLE = {"PLACED", "ACCEPTED"}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return _aware(dt).isoformat()


# --- Preview / confirmation -----------------------------------------------------------------------------

def preview_order(s: Session, user: User) -> PreviewOut:
    cart = get_or_create_cart(s, user)
    if not cart.items:
        raise DomainError("CART_EMPTY", "The cart is empty; add dishes before previewing an order")
    restaurant = s.get(Restaurant, cart.restaurant_id)
    ensure_orderable(restaurant, user)
    for item in cart.items:
        ensure_dish_safe(item.dish, user)
    view = cart_out(s, user, cart)

    # Only the newest preview is valid: an older confirmation id must not place a stale cart.
    s.execute(
        update(OrderPreview)
        .where(OrderPreview.user_id == user.id, OrderPreview.used_at.is_(None))
        .values(superseded=True)
    )
    now = utcnow()
    preview = OrderPreview(
        id=f"cnf_{secrets.token_urlsafe(18)}",
        user_id=user.id,
        restaurant_id=restaurant.id,
        cart_version=cart.version,
        items=[line.model_dump() for line in view.items],
        total=view.total,
        eta_minutes=view.eta_minutes or 0,
        delivery_address=user.address,
        requires_high_value_approval=view.total > config.HIGH_VALUE_LIMIT,
        created_at=now,
        expires_at=now + timedelta(seconds=config.PREVIEW_TTL_SECONDS),
    )
    s.add(preview)
    s.flush()

    warnings = list(view.warnings)
    if preview.requires_high_value_approval:
        next_step = (f"Show this preview. The total is above ₹{config.HIGH_VALUE_LIMIT}, so ask the user to "
                     "confirm the amount explicitly a second time, then call place_order with this "
                     "confirmation_id and high_value_approved=true.")
    else:
        next_step = ("Show this preview to the user and wait for an explicit 'yes'. Only then call place_order "
                     "with this confirmation_id.")
    return PreviewOut(
        confirmation_id=preview.id,
        expires_at=_iso(preview.expires_at),
        expires_in_seconds=config.PREVIEW_TTL_SECONDS,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=view.items,
        total=view.total,
        eta_minutes=preview.eta_minutes,
        delivery_address=preview.delivery_address,
        budget=user.budget,
        over_budget=view.over_budget,
        requires_high_value_approval=preview.requires_high_value_approval,
        warnings=warnings,
        next_step=next_step,
    )


def place_order(s: Session, user: User, confirmation_id: str, high_value_approved: bool = False) -> OrderOut:
    if not confirmation_id or not confirmation_id.startswith("cnf_"):
        raise DomainError("CONFIRMATION_REQUIRED",
                          "place_order needs the confirmation_id returned by preview_order")
    preview = s.get(OrderPreview, confirmation_id)
    if preview is None or preview.user_id != user.id:
        raise DomainError("INVALID_CONFIRMATION", "Unknown confirmation_id; call preview_order first")
    if preview.used_at is not None:
        existing = s.scalar(select(Order).where(Order.confirmation_id == preview.id))
        raise DomainError("CONFIRMATION_ALREADY_USED", "This confirmation_id was already used to place an order",
                          {"order_id": existing.id if existing else None})
    if preview.superseded:
        raise DomainError("CONFIRMATION_SUPERSEDED", "A newer preview exists; use its confirmation_id")
    if _aware(preview.expires_at) < utcnow():
        raise DomainError("CONFIRMATION_EXPIRED", "The confirmation_id expired; call preview_order again and "
                          "re-confirm with the user")
    cart = get_or_create_cart(s, user)
    if cart.version != preview.cart_version or cart.restaurant_id != preview.restaurant_id:
        raise DomainError("CART_CHANGED", "The cart changed after the preview; call preview_order again and "
                          "re-confirm with the user")
    if preview.requires_high_value_approval and not high_value_approved:
        raise DomainError(
            "HIGH_VALUE_APPROVAL_REQUIRED",
            f"Total ₹{preview.total} is above ₹{config.HIGH_VALUE_LIMIT}. Ask the user to confirm this amount "
            "again, then retry with high_value_approved=true. The confirmation_id is still valid.",
            {"total": preview.total},
        )
    restaurant = s.get(Restaurant, preview.restaurant_id)
    ensure_orderable(restaurant, user)
    for item in cart.items:
        ensure_dish_safe(item.dish, user)

    # Single-use: the conditional update means two concurrent calls cannot both succeed.
    claimed = s.execute(
        update(OrderPreview)
        .where(OrderPreview.id == preview.id, OrderPreview.used_at.is_(None))
        .values(used_at=utcnow())
    ).rowcount
    if claimed != 1:
        raise DomainError("CONFIRMATION_ALREADY_USED", "This confirmation_id was already used")

    now = utcnow()
    order = Order(
        id=f"ord_{secrets.token_hex(6)}",
        user_id=user.id,
        restaurant_id=restaurant.id,
        confirmation_id=preview.id,
        status="PLACED",
        total=preview.total,
        eta_minutes=preview.eta_minutes,
        delivery_address=preview.delivery_address,
        placed_at=now,
        status_updated_at=now,
    )
    for line in preview.items:
        order.items.append(OrderItem(dish_id=line["dish_id"], name=line["name"], unit_price=line["unit_price"],
                                     quantity=line["quantity"]))
    order.events.append(OrderEvent(status="PLACED", at=now, note="Order placed"))
    s.add(order)
    cart.items.clear()
    cart.restaurant_id = None
    cart.version += 1
    s.flush()
    from app.services.groups import close_group
    close_group(s, user)
    out = order_out(s, order)
    bus.publish(user.id, {"type": "order", "order": out.model_dump()})
    return out


# --- Lifecycle ------------------------------------------------------------------------------------------

def _schedule(order: Order) -> dict[str, float]:
    """Simulated minutes after placement at which each status is reached."""
    prep = max(i.dish.prep_minutes for i in order.items) if order.items else 15
    return {
        "ACCEPTED": 1,
        "PREPARING": 2,
        "OUT_FOR_DELIVERY": 2 + prep,
        "DELIVERED": max(order.eta_minutes, 3 + prep),
    }


def _sim_minutes_elapsed(order: Order, now: datetime) -> float:
    return (now - _aware(order.placed_at)).total_seconds() / config.SIM_SECONDS_PER_MINUTE


def advance_order(s: Session, order: Order, now: datetime | None = None) -> bool:
    """Move an order forward to wherever the simulated clock says it should be. Returns True if changed."""
    if order.status in TERMINAL:
        return False
    now = now or utcnow()
    elapsed = _sim_minutes_elapsed(order, now)
    schedule = _schedule(order)
    changed = False
    idx = LIFECYCLE.index(order.status)
    for status in LIFECYCLE[idx + 1:]:
        if elapsed < schedule[status]:
            break
        at = _aware(order.placed_at) + timedelta(seconds=schedule[status] * config.SIM_SECONDS_PER_MINUTE)
        if not _transition(s, order, order.status, status, at):
            break
        order.events.append(OrderEvent(status=status, at=at, note=_STATUS_NOTES[status]))
        changed = True
    if changed:
        s.flush()
        bus.publish(order.user_id, {"type": "order", "order": order_out(s, order).model_dump()})
    return changed


def _transition(s: Session, order: Order, expected: str, new: str, at: datetime) -> bool:
    """Compare-and-set on status so the simulator and concurrent requests never double-apply a step."""
    updated = s.execute(
        update(Order).where(Order.id == order.id, Order.status == expected)
        .values(status=new, status_updated_at=at)
        .execution_options(synchronize_session=False)
    ).rowcount
    s.expire(order, ["status", "status_updated_at"])
    if updated != 1:
        s.expire(order, ["events"])
        return False
    return True


_STATUS_NOTES = {
    "ACCEPTED": "Restaurant accepted the order",
    "PREPARING": "Kitchen is preparing your food",
    "OUT_FOR_DELIVERY": "Rider picked up your order",
    "DELIVERED": "Delivered. Enjoy your meal!",
}


def tick(s: Session) -> int:
    orders = s.scalars(select(Order).where(Order.status.not_in(TERMINAL))).all()
    return sum(1 for o in orders if advance_order(s, o))


def _get_user_order(s: Session, user: User, order_id: str | None) -> Order:
    if order_id:
        order = s.get(Order, order_id.strip())
        if order is None or order.user_id != user.id:
            raise NotFound("Order", order_id)
        return order
    order = s.scalar(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(1))
    if order is None:
        raise DomainError("NO_ORDERS", "This user has no orders yet", status_code=404)
    return order


def order_out(s: Session, order: Order) -> OrderOut:
    items = []
    for i in order.items:
        dish = s.get(Dish, i.dish_id)
        items.append(CartLine(dish_id=i.dish_id, name=i.name, unit_price=i.unit_price, quantity=i.quantity,
                              line_total=i.unit_price * i.quantity, veg_type=dish.veg_type if dish else "",
                              spice_level=dish.spice_level if dish else 0,
                              allergens=list(dish.allergens or []) if dish else []))
    if order.status in TERMINAL:
        remaining = 0
    else:
        elapsed = _sim_minutes_elapsed(order, utcnow())
        remaining = max(0, round(order.eta_minutes - elapsed))
    return OrderOut(
        order_id=order.id,
        status=order.status,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant.name,
        items=items,
        total=order.total,
        eta_minutes=order.eta_minutes,
        minutes_remaining=remaining,
        placed_at=_iso(order.placed_at),
        delivery_address=order.delivery_address,
        can_cancel=order.status in CANCELLABLE,
        timeline=[TimelineEntry(status=e.status, at=_iso(e.at), note=e.note) for e in order.events],
        cancel_reason=order.cancel_reason,
    )


def track_order(s: Session, user: User, order_id: str | None = None) -> OrderOut:
    order = _get_user_order(s, user, order_id)
    advance_order(s, order)
    return order_out(s, order)


def cancel_order(s: Session, user: User, order_id: str, reason: str | None = None) -> OrderOut:
    order = _get_user_order(s, user, order_id)
    advance_order(s, order)
    if order.status not in CANCELLABLE:
        raise DomainError("CANNOT_CANCEL", f"Order is {order.status}; only PLACED or ACCEPTED orders can be cancelled",
                          {"status": order.status})
    now = utcnow()
    if not _transition(s, order, order.status, "CANCELLED", now):
        raise DomainError("CANNOT_CANCEL", "The order moved on while cancelling; it can no longer be cancelled")
    order.cancel_reason = (reason or "Cancelled by user")[:300]
    order.events.append(OrderEvent(status="CANCELLED", at=now, note=order.cancel_reason))
    s.flush()
    out = order_out(s, order)
    bus.publish(user.id, {"type": "order", "order": out.model_dump()})
    return out


def list_orders(s: Session, user: User, limit: int = 20) -> list[OrderOut]:
    orders = s.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit))
    result = []
    for o in orders:
        advance_order(s, o)
        result.append(order_out(s, o))
    return result


def profile_out(s: Session, user: User) -> ProfileOut:
    orders = s.scalars(select(Order).where(Order.user_id == user.id, Order.status != "CANCELLED")
                       .order_by(Order.placed_at.desc()).limit(50)).all()
    counts: Counter[tuple[str, str]] = Counter()
    names: dict[tuple[str, str], tuple[str, str]] = {}
    for o in orders:
        for i in o.items:
            key = (o.restaurant_id, i.dish_id)
            counts[key] += 1
            names[key] = (o.restaurant.name, i.name)
    usual = [UsualOrder(restaurant_id=k[0], restaurant_name=names[k][0], dish_id=k[1], dish_name=names[k][1],
                        times_ordered=n) for k, n in counts.most_common(3)]
    recent = [OrderSummary(order_id=o.id, restaurant_name=o.restaurant.name, total=o.total, status=o.status,
                           placed_at=_iso(o.placed_at)) for o in orders[:5]]
    return ProfileOut(name=user.name, email=user.email, city=user.city, address=user.address, diet=user.diet,
                      allergens=list(user.allergens or []), budget=user.budget,
                      high_value_limit=config.HIGH_VALUE_LIMIT, usual_orders=usual, recent_orders=recent)
