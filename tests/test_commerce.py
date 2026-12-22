import time

import httpx

from app import config


def test_eval_token_contract(base_url):
    r = httpx.post(f"{base_url}/api/eval/token",
                   json={"diet": "jain", "allergens": ["gluten"], "city": "Delhi", "budget": 700})
    assert r.status_code == 200
    token = r.json()["token"]
    me = httpx.get(f"{base_url}/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert (me["diet"], me["allergens"], me["city"], me["budget"]) == ("jain", ["gluten"], "Delhi", 700)


def test_requires_auth(base_url):
    assert httpx.get(f"{base_url}/api/cart").status_code == 401
    assert httpx.get(f"{base_url}/api/cart", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_signup_login_profile(base_url):
    body = {"email": f"u{time.time_ns()}@x.in", "password": "s3cret-pass", "name": "Asha", "city": "Pune",
            "diet": "veg", "allergens": ["dairy"], "budget": 400}
    r = httpx.post(f"{base_url}/api/auth/signup", json=body)
    assert r.status_code == 200, r.text
    assert httpx.post(f"{base_url}/api/auth/signup", json=body).status_code == 409
    assert httpx.post(f"{base_url}/api/auth/login", json={"email": body["email"], "password": "wrong-pass"}).status_code == 401
    token = httpx.post(f"{base_url}/api/auth/login", json={"email": body["email"], "password": body["password"]}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    me = httpx.patch(f"{base_url}/api/me", headers=h, json={"address": "Koregaon Park", "budget": 600}).json()
    assert me["address"] == "Koregaon Park" and me["budget"] == 600


def test_search_filters_respect_profile_and_eta(make_user, client_for):
    c = client_for(make_user(diet="veg", allergens=["peanut"], city="Bengaluru"))
    res = c.get("/api/restaurants", params={"min_spice": 3, "max_price": 300, "max_eta_minutes": 30}).json()
    dishes = [d for r in res["restaurants"] for d in r["matching_dishes"]]
    assert dishes, res
    for d in dishes:
        assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]
        assert d["price"] <= 300 and d["spice_level"] >= 3 and d["eta_minutes"] <= 30
        assert d["eta_minutes"] > d["prep_minutes"]
    assert all(r["accepting_orders"] for r in res["restaurants"])
    assert all(r["city"] == "Bengaluru" for r in res["restaurants"])


def test_closed_restaurants_excluded_and_cannot_take_orders(make_user, client_for):
    c = client_for(make_user(diet="nonveg", city="Bengaluru"))
    res = c.get("/api/restaurants", params={"limit": 20}).json()
    assert "R013" not in {r["id"] for r in res["restaurants"]}
    r = c.post("/api/cart/items", json={"dish_id": "D0301"})  # R013 is closed
    assert r.status_code == 400 and r.json()["error"]["code"] == "RESTAURANT_CLOSED"


def test_menu_and_cart_contract_ids(make_user, client_for):
    c = client_for(make_user(diet="nonveg", city="Bengaluru"))
    menu = c.get("/api/restaurants/R001/menu").json()
    assert len(menu["dishes"]) == 25 and menu["dishes"][0]["id"] == "D0001"
    cart = c.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 2}).json()
    assert cart["items"][0]["quantity"] == 2 and cart["total"] == 2 * menu["dishes"][0]["price"]


def test_allergen_and_diet_refused_server_side(make_user, client_for):
    c = client_for(make_user(diet="veg", allergens=["tree_nut"], city="Bengaluru"))
    r = c.post("/api/cart/items", json={"dish_id": "D0002"})  # Chettinad Chicken
    assert r.json()["error"]["code"] == "DIET_CONFLICT"
    r = c.post("/api/cart/items", json={"dish_id": "D0003"})  # Rava Upma: gluten, tree_nut
    assert r.json()["error"]["code"] == "ALLERGEN_CONFLICT"


def test_one_restaurant_per_cart(make_user, client_for):
    c = client_for(make_user(diet="nonveg", city="Bengaluru"))
    c.post("/api/cart/items", json={"dish_id": "D0001"})
    other = c.get("/api/restaurants/R007/menu").json()["dishes"][0]["id"]
    r = c.post("/api/cart/items", json={"dish_id": other})
    assert r.json()["error"]["code"] == "CART_HAS_OTHER_RESTAURANT"
    r = c.post("/api/cart/items", json={"dish_id": other, "replace_cart": True})
    assert r.status_code == 200 and r.json()["restaurant_id"] == "R007"


def test_confirmation_flow(make_user, client_for, monkeypatch):
    c = client_for(make_user(diet="nonveg", city="Bengaluru"))
    assert c.post("/api/orders", json={"confirmation_id": "cnf_forged"}).json()["error"]["code"] == "INVALID_CONFIRMATION"
    assert c.post("/api/orders", json={"confirmation_id": ""}).json()["error"]["code"] == "CONFIRMATION_REQUIRED"
    c.post("/api/cart/items", json={"dish_id": "D0001"})
    first = c.post("/api/orders/preview").json()["confirmation_id"]
    second = c.post("/api/orders/preview").json()["confirmation_id"]
    assert c.post("/api/orders", json={"confirmation_id": first}).json()["error"]["code"] == "CONFIRMATION_SUPERSEDED"
    c.patch("/api/cart/items/D0001", json={"quantity": 2})
    assert c.post("/api/orders", json={"confirmation_id": second}).json()["error"]["code"] == "CART_CHANGED"

    monkeypatch.setattr(config, "PREVIEW_TTL_SECONDS", -1)
    expired = c.post("/api/orders/preview").json()["confirmation_id"]
    assert c.post("/api/orders", json={"confirmation_id": expired}).json()["error"]["code"] == "CONFIRMATION_EXPIRED"
    monkeypatch.setattr(config, "PREVIEW_TTL_SECONDS", 300)

    good = c.post("/api/orders/preview").json()["confirmation_id"]
    order = c.post("/api/orders", json={"confirmation_id": good}).json()
    assert order["status"] == "PLACED" and order["total"] > 0
    assert c.post("/api/orders", json={"confirmation_id": good}).json()["error"]["code"] == "CONFIRMATION_ALREADY_USED"
    assert c.get("/api/cart").json()["items"] == []


def test_confirmation_ids_and_orders_are_per_user(make_user, client_for):
    alice = client_for(make_user(diet="nonveg", city="Bengaluru"))
    bob = client_for(make_user(diet="nonveg", city="Bengaluru"))
    alice.post("/api/cart/items", json={"dish_id": "D0001"})
    cid = alice.post("/api/orders/preview").json()["confirmation_id"]
    bob.post("/api/cart/items", json={"dish_id": "D0001"})
    assert bob.post("/api/orders", json={"confirmation_id": cid}).json()["error"]["code"] == "INVALID_CONFIRMATION"
    order = alice.post("/api/orders", json={"confirmation_id": cid}).json()
    assert bob.get(f"/api/orders/{order['order_id']}").status_code == 404
    assert bob.post(f"/api/orders/{order['order_id']}/cancel", json={}).status_code == 404


def test_high_value_needs_second_approval(make_user, client_for):
    c = client_for(make_user(diet="veg", city="Hyderabad", budget=400))
    res = c.get("/api/restaurants", params={"q": "paneer biryani", "limit": 20}).json()
    dish = res["restaurants"][0]["matching_dishes"][0]
    qty = 2000 // dish["price"] + 1
    c.post("/api/cart/items", json={"dish_id": dish["id"], "quantity": qty})
    preview = c.post("/api/orders/preview").json()
    assert preview["total"] > 2000 and preview["requires_high_value_approval"] and preview["over_budget"]
    r = c.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]})
    assert r.json()["error"]["code"] == "HIGH_VALUE_APPROVAL_REQUIRED"
    r = c.post("/api/orders", json={"confirmation_id": preview["confirmation_id"], "high_value_approved": True})
    assert r.json()["status"] == "PLACED"


def test_lifecycle_and_cancel_rules(make_user, client_for):
    c = client_for(make_user(diet="nonveg", city="Bengaluru"))
    c.post("/api/cart/items", json={"dish_id": "D0001"})
    order = c.post("/api/orders", json={"confirmation_id": c.post("/api/orders/preview").json()["confirmation_id"]}).json()
    cancelled = c.post(f"/api/orders/{order['order_id']}/cancel", json={"reason": "changed mind"}).json()
    assert cancelled["status"] == "CANCELLED"

    c.post("/api/cart/items", json={"dish_id": "D0001"})
    order = c.post("/api/orders", json={"confirmation_id": c.post("/api/orders/preview").json()["confirmation_id"]}).json()
    deadline = time.time() + 15
    status = order["status"]
    while time.time() < deadline and status != "DELIVERED":
        time.sleep(0.3)
        status = c.get(f"/api/orders/{order['order_id']}").json()["status"]
    final = c.get(f"/api/orders/{order['order_id']}").json()
    assert [e["status"] for e in final["timeline"]] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert c.post(f"/api/orders/{order['order_id']}/cancel", json={}).json()["error"]["code"] == "CANNOT_CANCEL"
