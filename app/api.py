import asyncio
import json
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import config
from app.db import SessionLocal
from app.errors import DomainError
from app.events import bus
from app.models import User
from app.schemas import CartOut, MenuResult, OrderOut, PreviewOut, ProfileOut, SearchResult
from app.services import auth, cart, catalog, groups, orders, suggest, voice

router = APIRouter(prefix="/api")


def get_session() -> Iterator[Session]:
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


# scope="function": commit before the response is sent, so a client's next request sees the write.
SessionDep = Annotated[Session, Depends(get_session, scope="function")]


def current_user(s: SessionDep, authorization: Annotated[str | None, Header()] = None) -> User:
    return auth.user_for_token(s, auth.bearer_from_header(authorization))


UserDep = Annotated[User, Depends(current_user)]


# --- Auth & profile -------------------------------------------------------------------------------------

class SignupIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=200)
    name: str = Field(default="Twiggy user", max_length=120)
    city: str
    diet: str = "veg"
    allergens: list[str] = []
    budget: int | None = None
    address: str | None = Field(default=None, max_length=500)


class LoginIn(BaseModel):
    email: str
    password: str


class TokenOut(BaseModel):
    token: str
    profile: ProfileOut | None = None


class ProfilePatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    city: str | None = None
    address: str | None = Field(default=None, max_length=500)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = Field(default=None, gt=0)


@router.post("/auth/signup", response_model=TokenOut)
def signup(body: SignupIn, s: SessionDep) -> TokenOut:
    if "@" not in body.email:
        raise DomainError("INVALID_EMAIL", "Enter a valid email")
    user = auth.create_user(s, email=body.email, password=body.password, name=body.name, diet=body.diet,
                            allergens=body.allergens, city=body.city, budget=body.budget, address=body.address)
    return TokenOut(token=auth.issue_token(s, user, "session"), profile=orders.profile_out(s, user))


@router.post("/auth/login", response_model=TokenOut)
def login(body: LoginIn, s: SessionDep) -> TokenOut:
    user, token = auth.login(s, body.email, body.password)
    return TokenOut(token=token, profile=orders.profile_out(s, user))


@router.post("/auth/logout")
def logout(s: SessionDep, user: UserDep, authorization: Annotated[str | None, Header()] = None) -> dict:
    auth.revoke_token(s, auth.bearer_from_header(authorization) or "")
    return {"ok": True}


@router.get("/me", response_model=ProfileOut)
def me(s: SessionDep, user: UserDep) -> ProfileOut:
    return orders.profile_out(s, user)


@router.patch("/me", response_model=ProfileOut)
def update_me(body: ProfilePatch, s: SessionDep, user: UserDep) -> ProfileOut:
    auth.update_profile(s, user, **body.model_dump(exclude_none=True))
    return orders.profile_out(s, user)


@router.post("/me/mcp-token", response_model=TokenOut)
def new_mcp_token(s: SessionDep, user: UserDep) -> TokenOut:
    """A long-lived token to paste into Claude Desktop / Cursor / MCP Inspector."""
    return TokenOut(token=auth.issue_token(s, user, "mcp", ttl_days=365))


class EvalProfileIn(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str | None = None
    budget: int | None = None


@router.post("/eval/token")
def eval_token(body: EvalProfileIn, s: SessionDep) -> dict:
    """Required test contract: create a fresh user with this profile and return an MCP bearer token."""
    if not config.EVAL_TOKEN_ENABLED:
        raise DomainError("DISABLED", "Eval tokens are disabled on this deployment", status_code=403)
    user, token = auth.create_eval_user(s, body.diet, body.allergens, body.city, body.budget)
    return {"token": token, "user_id": user.id, "profile": orders.profile_out(s, user).model_dump()}


# --- Commerce -------------------------------------------------------------------------------------------

@router.get("/restaurants", response_model=SearchResult)
def search(
    s: SessionDep,
    user: UserDep,
    q: str | None = None,
    cuisine: str | None = None,
    diet: str | None = None,
    avoid_allergens: Annotated[list[str] | None, Query()] = None,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    include_closed: bool = False,
    sort_by: str = "relevance",
    limit: int = 8,
) -> SearchResult:
    return catalog.search_restaurants(s, user, query=q, cuisine=cuisine, diet=diet, avoid_allergens=avoid_allergens,
                                      max_price=max_price, min_rating=min_rating, max_eta_minutes=max_eta_minutes,
                                      min_spice=min_spice, max_spice=max_spice, include_closed=include_closed,
                                      sort_by=sort_by, limit=limit)


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuResult)
def menu(restaurant_id: str, s: SessionDep, user: UserDep, only_allowed: bool = False) -> MenuResult:
    return catalog.get_menu(s, user, restaurant_id, only_allowed=only_allowed)


class AddItemIn(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1)
    replace_cart: bool = False


class QuantityIn(BaseModel):
    quantity: int = Field(ge=0)


@router.get("/cart", response_model=CartOut)
def get_cart(s: SessionDep, user: UserDep) -> CartOut:
    return cart.cart_out(s, user)


@router.post("/cart/items", response_model=CartOut)
def add_item(body: AddItemIn, s: SessionDep, user: UserDep) -> CartOut:
    return cart.add_to_cart(s, user, body.dish_id, body.quantity, replace_cart=body.replace_cart)


@router.patch("/cart/items/{dish_id}", response_model=CartOut)
def set_quantity(dish_id: str, body: QuantityIn, s: SessionDep, user: UserDep) -> CartOut:
    return cart.update_cart_item(s, user, dish_id, body.quantity)


@router.delete("/cart", response_model=CartOut)
def empty_cart(s: SessionDep, user: UserDep) -> CartOut:
    return cart.clear_cart(s, user)


class PlaceIn(BaseModel):
    confirmation_id: str
    high_value_approved: bool = False


class CancelIn(BaseModel):
    reason: str | None = None


@router.post("/orders/preview", response_model=PreviewOut)
def preview(s: SessionDep, user: UserDep) -> PreviewOut:
    return orders.preview_order(s, user)


@router.post("/orders", response_model=OrderOut)
def place(body: PlaceIn, s: SessionDep, user: UserDep) -> OrderOut:
    return orders.place_order(s, user, body.confirmation_id, body.high_value_approved)


@router.get("/orders", response_model=list[OrderOut])
def my_orders(s: SessionDep, user: UserDep) -> list[OrderOut]:
    return orders.list_orders(s, user)


@router.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str, s: SessionDep, user: UserDep) -> OrderOut:
    return orders.track_order(s, user, order_id)


@router.post("/orders/{order_id}/cancel", response_model=OrderOut)
def cancel(order_id: str, body: CancelIn, s: SessionDep, user: UserDep) -> OrderOut:
    return orders.cancel_order(s, user, order_id, body.reason)


# --- Live events (order tracking pushed to the browser) -------------------------------------------------

def sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


def user_id_for_header(authorization: str | None) -> int:
    """Resolve the user with a short-lived session so long-running streams don't pin a DB connection."""
    s = SessionLocal()
    try:
        return auth.user_for_token(s, auth.bearer_from_header(authorization)).id
    finally:
        s.close()


@router.get("/suggestions")
def suggestions(user: UserDep) -> dict:
    return suggest.suggestions(user.city, user.diet)


@router.get("/voice/lexicon")
def voice_lexicon(s: SessionDep, user: UserDep) -> dict:
    return {"words": voice.lexicon(s)}


class GroupJoinIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class GroupAddIn(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=20)


def _group_token(x_group_token: Annotated[str | None, Header()] = None) -> str | None:
    return x_group_token


@router.post("/groups")
def create_group(s: SessionDep, user: UserDep) -> dict:
    group = groups.open_group(s, user)
    return groups.group_view(s, group, user)


@router.post("/groups/close")
def close_group(s: SessionDep, user: UserDep) -> dict:
    groups.close_group(s, user)
    return {"ok": True}


@router.get("/groups/{code}")
def group_public(code: str, s: SessionDep) -> dict:
    group = groups.get_open(s, code)
    host = s.get(User, group.host_user_id)
    return {"code": group.code, "host_name": host.name, "city": host.city, "open": True}


@router.post("/groups/{code}/join")
def group_join(code: str, body: GroupJoinIn, s: SessionDep) -> dict:
    group, token = groups.join(s, code, body.name)
    host = s.get(User, group.host_user_id)
    view = groups.group_view(s, group, host, body.name.strip())
    view["member_token"] = token
    return view


@router.get("/groups/{code}/me")
def group_me(code: str, s: SessionDep, x_group_token: Annotated[str | None, Header()] = None) -> dict:
    group, member, host = groups.member_for(s, code, x_group_token)
    return groups.group_view(s, group, host, member.name)


@router.get("/groups/{code}/search")
def group_search(code: str, s: SessionDep, q: str | None = None,
                 x_group_token: Annotated[str | None, Header()] = None) -> SearchResult:
    _, _, host = groups.member_for(s, code, x_group_token)
    return groups.search_for_group(s, host, q)


@router.post("/groups/{code}/items")
def group_add(code: str, body: GroupAddIn, s: SessionDep,
              x_group_token: Annotated[str | None, Header()] = None) -> dict:
    group, member, host = groups.member_for(s, code, x_group_token)
    updated = groups.add_for_member(s, host, member, body.dish_id, body.quantity)
    bus.publish(host.id, {"type": "cart", "cart": updated.model_dump()})
    return groups.group_view(s, group, host, member.name)


@router.get("/events")
async def events(request: Request, authorization: Annotated[str | None, Header()] = None) -> StreamingResponse:
    user_id = await asyncio.to_thread(user_id_for_header, authorization)
    queue = bus.subscribe(user_id)

    async def stream():
        try:
            yield sse({"type": "hello"})
            while not await request.is_disconnected():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                    yield sse(event)
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            bus.unsubscribe(user_id, queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
