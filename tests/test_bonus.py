import httpx


def test_suggestions_include_meal_period(make_user, client_for):
    c = client_for(make_user(diet="veg", city="Mumbai"))
    data = c.get("/api/suggestions").json()
    assert data["period"] in {"breakfast", "lunch", "snack", "dinner", "late night"}
    assert data["chips"]
    assert "Mumbai" in data["summary"]


def test_voice_lexicon_has_dish_names(make_user, client_for):
    words = client_for(make_user()).get("/api/voice/lexicon").json()["words"]
    assert "Masala Dosa" in words
    assert "Bengaluru" in words


def test_group_friend_adds_to_host_cart(base_url, make_user, client_for):
    host = client_for(make_user(diet="veg", allergens=["peanut"], city="Bengaluru"))
    group = host.post("/api/groups").json()
    code = group["code"]
    joined = httpx.post(f"{base_url}/api/groups/{code}/join", json={"name": "Riya"}).json()
    token = joined["member_token"]
    headers = {"X-Group-Token": token}
    found = httpx.get(f"{base_url}/api/groups/{code}/search", params={"q": "dosa"}, headers=headers).json()
    dish = found["restaurants"][0]["matching_dishes"][0]
    assert dish["veg_type"] == "veg" and "peanut" not in dish["allergens"]
    added = httpx.post(f"{base_url}/api/groups/{code}/items", headers=headers,
                       json={"dish_id": dish["id"], "quantity": 1}).json()
    assert added["cart"]["items"][0]["added_by"] == "Riya"
    assert host.get("/api/cart").json()["items"][0]["dish_id"] == dish["id"]

    menu = host.get("/api/restaurants/R001/menu").json()
    chicken = next(d for d in menu["dishes"] if d["veg_type"] == "nonveg")
    refused = httpx.post(f"{base_url}/api/groups/{code}/items", headers=headers,
                         json={"dish_id": chicken["id"], "quantity": 1})
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "DIET_CONFLICT"
