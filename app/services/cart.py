from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.errors import DomainError, NotFound
from app.geo import delivery_eta, haversine_km
from app.guardrails import dish_violations
from app.models import Cart, CartItem, Dish, Restaurant, User, utcnow
from app.schemas import CartLine, CartOut
from app.services.catalog import accepting_orders, deliverable, user_constraints


def get_or_create_cart(s: Session, user: User) -> Cart:
    cart = s.get(Cart, user.id)
    if cart is None:
        cart = Cart(user_id=user.id, version=0)
        s.add(cart)
        s.flush()
    return cart


def _touch(cart: Cart) -> None:
    cart.version += 1
    cart.updated_at = utcnow()
    if not cart.items:
        cart.restaurant_id = None


def ensure_orderable(r: Restaurant, user: User) -> None:
    if not accepting_orders(r):
        raise DomainError("RESTAURANT_CLOSED", f"{r.name} ({r.id}) is closed and cannot take orders",
                          {"restaurant_id": r.id})
    if not deliverable(r, user):
        raise DomainError("OUT_OF_DELIVERY_AREA",
                          f"{r.name} is in {r.city}; your delivery address is in {user.city}",
                          {"restaurant_id": r.id})


def ensure_dish_safe(d: Dish, user: User, extra_diet: str | None = None,
                     extra_allergens: list[str] | None = None) -> None:
    c = user_constraints(user, extra_diet, extra_allergens)
    reasons = dish_violations(d.name, d.veg_type, d.jain_friendly, d.allergens or [], c)
    if reasons:
        code = "ALLERGEN_CONFLICT" if any(r.startswith("allergen") for r in reasons) else "DIET_CONFLICT"
        raise DomainError(code, f"Refused: {d.name} ({d.id}) is unsafe for this user: {'; '.join(reasons)}",
                          {"dish_id": d.id, "reasons": reasons, "diet": c.diet, "allergens": list(c.allergens)})


def cart_out(s: Session, user: User, cart: Cart | None = None) -> CartOut:
    cart = cart or get_or_create_cart(s, user)
    lines = [
        CartLine(dish_id=i.dish.id, name=i.dish.name, unit_price=i.dish.price, quantity=i.quantity,
                 line_total=i.dish.price * i.quantity, veg_type=i.dish.veg_type, spice_level=i.dish.spice_level,
                 allergens=list(i.dish.allergens or []), added_by=i.added_by)
        for i in cart.items
    ]
    total = sum(line.line_total for line in lines)
    restaurant = s.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None
    eta = None
    warnings: list[str] = []
    if restaurant and cart.items:
        dist = haversine_km((user.lat, user.lng), (restaurant.lat, restaurant.lng))
        eta = delivery_eta(max(i.dish.prep_minutes for i in cart.items), dist)
        if not accepting_orders(restaurant):
            warnings.append(f"{restaurant.name} is closed now; this cart cannot be ordered.")
    if total > user.budget:
        warnings.append(f"Total ₹{total} is over the user's budget of ₹{user.budget}.")
    if total > config.HIGH_VALUE_LIMIT:
        warnings.append(f"Total ₹{total} is above ₹{config.HIGH_VALUE_LIMIT}; a second explicit approval is required.")
    return CartOut(
        restaurant_id=restaurant.id if restaurant else None,
        restaurant_name=restaurant.name if restaurant else None,
        items=lines,
        item_count=sum(line.quantity for line in lines),
        total=total,
        eta_minutes=eta,
        budget=user.budget,
        over_budget=total > user.budget,
        above_high_value_limit=total > config.HIGH_VALUE_LIMIT,
        warnings=warnings,
    )


def add_to_cart(s: Session, user: User, dish_id: str, quantity: int = 1, replace_cart: bool = False,
                diet: str | None = None, avoid_allergens: list[str] | None = None,
                added_by: str | None = None) -> CartOut:
    if quantity < 1 or quantity > config.MAX_ITEM_QUANTITY:
        raise DomainError("INVALID_QUANTITY", f"quantity must be between 1 and {config.MAX_ITEM_QUANTITY}")
    dish = s.get(Dish, dish_id.strip().upper())
    if dish is None:
        raise NotFound("Dish", dish_id)
    restaurant = dish.restaurant
    ensure_orderable(restaurant, user)
    ensure_dish_safe(dish, user, diet, avoid_allergens)

    cart = get_or_create_cart(s, user)
    if cart.items and cart.restaurant_id != restaurant.id:
        if not replace_cart:
            current = s.get(Restaurant, cart.restaurant_id)
            raise DomainError(
                "CART_HAS_OTHER_RESTAURANT",
                f"Cart already has items from {current.name if current else cart.restaurant_id}. "
                "A cart holds one restaurant; ask the user, then retry with replace_cart=true to start over.",
                {"cart_restaurant_id": cart.restaurant_id},
            )
        cart.items.clear()
        s.flush()
    cart.restaurant_id = restaurant.id
    existing = next((i for i in cart.items if i.dish_id == dish.id), None)
    if existing:
        new_qty = existing.quantity + quantity
        if new_qty > config.MAX_ITEM_QUANTITY:
            raise DomainError("INVALID_QUANTITY", f"At most {config.MAX_ITEM_QUANTITY} of one dish per order")
        existing.quantity = new_qty
        if added_by and added_by not in (existing.added_by or ""):
            existing.added_by = ", ".join(x for x in (existing.added_by, added_by) if x)
    else:
        cart.items.append(CartItem(user_id=user.id, dish_id=dish.id, quantity=quantity, added_by=added_by))
    _touch(cart)
    s.flush()
    s.refresh(cart)
    return cart_out(s, user, cart)


def update_cart_item(s: Session, user: User, dish_id: str, quantity: int) -> CartOut:
    if quantity < 0 or quantity > config.MAX_ITEM_QUANTITY:
        raise DomainError("INVALID_QUANTITY", f"quantity must be between 0 and {config.MAX_ITEM_QUANTITY}")
    cart = get_or_create_cart(s, user)
    item = next((i for i in cart.items if i.dish_id == dish_id.strip().upper()), None)
    if item is None:
        raise DomainError("NOT_IN_CART", f"{dish_id} is not in the cart")
    if quantity == 0:
        cart.items.remove(item)
    else:
        item.quantity = quantity
    _touch(cart)
    s.flush()
    s.refresh(cart)
    return cart_out(s, user, cart)


def clear_cart(s: Session, user: User) -> CartOut:
    cart = get_or_create_cart(s, user)
    cart.items.clear()
    _touch(cart)
    s.flush()
    return cart_out(s, user, cart)


def cart_items_for(s: Session, user: User) -> list[CartItem]:
    return list(s.scalars(select(CartItem).where(CartItem.user_id == user.id).order_by(CartItem.id)))
