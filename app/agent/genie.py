"""Genie: Twiggy's own agent. It talks to the Twiggy MCP server as an ordinary MCP client.

What the LLM decides: which dishes to search, what to put in the cart, when to ask a clarifying question.
What code decides (never the LLM):
- place_order is not exposed to the model at all. The confirmation id from preview_order is redacted from
  what the model sees and held here; Genie places the order only when the user's own message is an explicit
  "yes" (`policy.is_affirmative`) for the current preview.
- Totals above ₹2,000 (or above a money limit the user stated) need a second explicit "yes".
- Constraints the user states in chat are merged into every search/menu/add_to_cart call.
"""

import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from mcp import Client
from mcp.client.oauth import BearerAuth

from app import config
from app.agent.llm import LLM, Usage, parse_args
from app.agent.policy import SessionConstraints, ambiguity_hint, is_affirmative, is_negative
from app.agent.prompts import build_system_prompt
from app.guardrails import normalize_diet, stricter_diet

HIDDEN_FROM_MODEL = {"place_order"}
CART_MUTATIONS = {"add_to_cart", "update_cart_item", "clear_cart"}
CONSTRAINED_TOOLS = {"search_restaurants", "get_menu", "add_to_cart"}
MAX_HISTORY_MESSAGES = 40


@dataclass
class PendingPreview:
    confirmation_id: str
    total: int
    restaurant_name: str
    requires_high_value: bool
    approvals_needed: int
    reasons: list[str]
    approvals_given: int = 0


@dataclass
class Conversation:
    id: str
    user_id: int
    messages: list[dict[str, Any]] = field(default_factory=list)
    constraints: SessionConstraints = field(default_factory=SessionConstraints)
    pending: PendingPreview | None = None
    usage: Usage = field(default_factory=Usage)
    updated_at: float = field(default_factory=time.time)


class ConversationStore:
    def __init__(self, ttl_seconds: int = 6 * 3600):
        self._items: dict[str, Conversation] = {}
        self._ttl = ttl_seconds

    def get_or_create(self, user_id: int, conversation_id: str | None) -> Conversation:
        self._evict()
        conv = self._items.get(conversation_id or "")
        if conv is None or conv.user_id != user_id:
            conv = Conversation(id=uuid.uuid4().hex, user_id=user_id)
            self._items[conv.id] = conv
        conv.updated_at = time.time()
        return conv

    def drop(self, conversation_id: str, user_id: int) -> None:
        conv = self._items.get(conversation_id)
        if conv and conv.user_id == user_id:
            del self._items[conversation_id]

    def _evict(self) -> None:
        cutoff = time.time() - self._ttl
        for k in [k for k, v in self._items.items() if v.updated_at < cutoff]:
            del self._items[k]


store = ConversationStore()
_tool_cache: list[dict[str, Any]] | None = None


@dataclass
class ToolOutcome:
    ok: bool
    data: dict[str, Any] | None
    error: str | None

    @property
    def error_code(self) -> str | None:
        m = re.search(r"\[([A-Z_]+)\]", self.error or "")
        return m.group(1) if m else None


class Genie:
    def __init__(self, token: str, llm: LLM | None = None, mcp_url: str | None = None):
        self.token = token
        self.llm = llm or LLM()
        self.mcp_url = mcp_url or config.INTERNAL_MCP_URL

    # --- MCP plumbing -----------------------------------------------------------------------------------

    def _client(self) -> Client:
        return Client(self.mcp_url, auth=BearerAuth(self.token, allow_insecure_http=True))

    async def _tools_for_model(self, client: Client) -> list[dict[str, Any]]:
        global _tool_cache
        if _tool_cache is None:
            listed = await client.list_tools()
            _tool_cache = [
                {"type": "function", "function": {"name": t.name, "description": t.description or "",
                                                  "parameters": t.input_schema}}
                for t in listed.tools if t.name not in HIDDEN_FROM_MODEL
            ]
        return _tool_cache

    @staticmethod
    async def _call(client: Client, name: str, args: dict[str, Any]) -> ToolOutcome:
        try:
            res = await client.call_tool(name, args)
        except Exception as e:  # transport / protocol failure
            return ToolOutcome(False, None, f"[TOOL_FAILED] {e}")
        text = "".join(getattr(c, "text", "") for c in res.content or [])
        if res.is_error:
            return ToolOutcome(False, None, text.removeprefix(f"Error executing tool {name}: "))
        data = res.structured_content
        if data is None:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = {"text": text}
        return ToolOutcome(True, data, None)

    # --- Guards -----------------------------------------------------------------------------------------

    @staticmethod
    def _guard_args(name: str, args: dict[str, Any], c: SessionConstraints) -> dict[str, Any]:
        args = {k: v for k, v in args.items() if v is not None}
        if name in CONSTRAINED_TOOLS:
            if c.allergens:
                args["avoid_allergens"] = sorted({*(args.get("avoid_allergens") or []), *c.allergens})
            try:
                model_diet = normalize_diet(args.get("diet")) if args.get("diet") else None
            except ValueError:
                model_diet = None
            diet = stricter_diet(c.diet, model_diet) if c.diet else model_diet
            if diet:
                args["diet"] = diet
            else:
                args.pop("diet", None)
        if name == "search_restaurants" and c.max_total and not args.get("max_price"):
            args["max_price"] = c.max_total
        return args

    @staticmethod
    def _compact(name: str, data: dict[str, Any]) -> dict[str, Any]:
        """Smaller tool results for the model; the confirmation id never reaches it."""
        def dish(d: dict) -> dict:
            out = {"id": d["id"], "name": d["name"], "price": d["price"], "veg_type": d["veg_type"],
                   "spice": d["spice_level"], "allergens": d["allergens"], "eta_min": d["eta_minutes"],
                   "rating": d["rating"]}
            if not d.get("allowed_for_you", True):
                out["BLOCKED"] = d.get("blocked_reasons")
            return out

        def rest(r: dict) -> dict:
            out = {"id": r["id"], "name": r["name"], "cuisine": r["cuisine"], "rating": r["rating"],
                   "accepting_orders": r["accepting_orders"]}
            if r.get("content_warning"):
                out["content_warning"] = r["content_warning"]
                out["description"] = r["description"]
            return out

        if name == "search_restaurants":
            return {
                "applied_constraints": data["applied_constraints"],
                "restaurants": [{**rest(r), "min_eta_min": r["min_eta_minutes"],
                                 "dishes": [dish(d) for d in r["matching_dishes"][:3]]}
                                for r in data["restaurants"][:5]],
                "closed_matches": data.get("closed_matches"),
                "hidden_unsafe": [f"{e['dish_name']}: {'; '.join(e['reasons'])}"
                                  for e in data.get("excluded_for_safety", [])[:4]],
                "suggestions": data.get("suggestions"),
                "note": data.get("note"),
            }
        if name == "get_menu":
            return {"restaurant": rest(data["restaurant"]), "note": data.get("note"),
                    "applied_constraints": data["applied_constraints"],
                    "dishes": [dish(d) for d in data["dishes"]]}
        if name == "preview_order":
            return {**data, "confirmation_id": "(held by Genie; the user must reply yes)",
                    "next_step": "Summarize the preview and ask the user to reply yes to place it."}
        return data

    def _cart_notes(self, conv: Conversation, cart: dict[str, Any]) -> list[str]:
        notes = []
        if conv.constraints.max_total and cart.get("total", 0) > conv.constraints.max_total:
            notes.append(f"Cart total ₹{cart['total']} exceeds the user's stated limit of "
                         f"₹{conv.constraints.max_total}. Fix the cart or tell the user.")
        return notes

    # --- Turn handling ----------------------------------------------------------------------------------

    async def run_turn(self, conv: Conversation, text: str) -> AsyncIterator[dict[str, Any]]:
        text = text.strip()[:2000]
        new_constraints = conv.constraints.update_from(text)
        if new_constraints:
            yield {"type": "constraints", "constraints": conv.constraints.__dict__, "added": new_constraints}

        async with self._client() as client:
            if conv.pending and is_affirmative(text):
                async for ev in self._confirm(conv, client, text):
                    yield ev
                return
            if conv.pending and is_negative(text):
                conv.pending = None
                reply = "Okay, I won't place it. Your cart is still there. Want to change something?"
                conv.messages += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
                yield {"type": "preview_cleared"}
                yield {"type": "text", "delta": reply}
                yield {"type": "done", "usage": conv.usage.__dict__}
                return
            async for ev in self._llm_turn(conv, client, text):
                yield ev

    async def _confirm(self, conv: Conversation, client: Client, text: str) -> AsyncIterator[dict[str, Any]]:
        p = conv.pending
        assert p is not None
        p.approvals_given += 1
        conv.messages.append({"role": "user", "content": text})
        if p.approvals_given < p.approvals_needed:
            reply = (f"Just to double-check: this order is **₹{p.total}** ({'; '.join(p.reasons)}). "
                     "Reply **yes** once more to place it, or tell me what to change.")
            conv.messages.append({"role": "assistant", "content": reply})
            yield {"type": "confirm_again", "total": p.total, "reasons": p.reasons}
            yield {"type": "text", "delta": reply}
            yield {"type": "done", "usage": conv.usage.__dict__}
            return

        args = {"confirmation_id": p.confirmation_id, "high_value_approved": p.requires_high_value}
        yield {"type": "tool_call", "id": "genie_place", "name": "place_order",
               "args": {**args, "confirmation_id": "cnf_…"}}
        outcome = await self._call(client, "place_order", args)
        yield {"type": "tool_result", "id": "genie_place", "name": "place_order", "ok": outcome.ok,
               "summary": self._summary("place_order", outcome)}
        if outcome.ok:
            order = outcome.data
            conv.pending = None
            reply = (f"Order placed! 🎉 **{order['order_id']}** from {order['restaurant_name']}, "
                     f"₹{order['total']}, arriving in about {order['eta_minutes']} min. "
                     "I'll post live updates here.")
            yield {"type": "order", "order": order}
            yield {"type": "cart", "cart": (await self._call(client, "view_cart", {})).data}
        elif outcome.error_code in {"CONFIRMATION_EXPIRED", "CART_CHANGED", "CONFIRMATION_SUPERSEDED"}:
            conv.pending = None
            refreshed = await self._call(client, "preview_order", {})
            if refreshed.ok:
                self._set_pending(conv, refreshed.data)
                yield {"type": "preview", "preview": self._public_preview(refreshed.data, conv)}
                reply = (f"That preview had expired, so I refreshed it: ₹{refreshed.data['total']}, "
                         f"ETA {refreshed.data['eta_minutes']} min. Reply **yes** to place it.")
            else:
                reply = f"I couldn't place the order: {outcome.error}"
        else:
            conv.pending = None
            reply = f"I couldn't place the order: {outcome.error}"
        conv.messages.append({"role": "assistant", "content": reply})
        yield {"type": "text", "delta": reply}
        yield {"type": "done", "usage": conv.usage.__dict__}

    def _set_pending(self, conv: Conversation, preview: dict[str, Any]) -> None:
        reasons = []
        if preview["requires_high_value_approval"]:
            reasons.append(f"above the ₹{config.HIGH_VALUE_LIMIT} limit")
        if conv.constraints.max_total and preview["total"] > conv.constraints.max_total:
            reasons.append(f"over the ₹{conv.constraints.max_total} you mentioned")
        conv.pending = PendingPreview(
            confirmation_id=preview["confirmation_id"], total=preview["total"],
            restaurant_name=preview["restaurant_name"],
            requires_high_value=preview["requires_high_value_approval"],
            approvals_needed=2 if reasons else 1, reasons=reasons,
        )

    @staticmethod
    def _public_preview(preview: dict[str, Any], conv: Conversation) -> dict[str, Any]:
        out = {k: v for k, v in preview.items() if k not in ("confirmation_id", "next_step")}
        out["approvals_needed"] = conv.pending.approvals_needed if conv.pending else 1
        out["extra_reasons"] = conv.pending.reasons if conv.pending else []
        return out

    async def _llm_turn(self, conv: Conversation, client: Client, text: str) -> AsyncIterator[dict[str, Any]]:
        tools = await self._tools_for_model(client)
        profile = (await self._call(client, "get_profile", {})).data or {}
        cart = (await self._call(client, "view_cart", {})).data or {}
        weather = ""
        try:
            import asyncio
            from app.services.suggest import suggestions
            weather = (await asyncio.to_thread(suggestions, profile.get("city") or "Bengaluru",
                                               profile.get("diet") or "veg"))["summary"]
        except Exception:
            weather = ""
        system = build_system_prompt(profile, conv.constraints.as_text(), weather)
        if cart.get("items"):
            system += "\n\nCurrent cart: " + json.dumps(
                {"restaurant": cart["restaurant_name"], "total": cart["total"],
                 "items": [{"dish_id": i["dish_id"], "name": i["name"], "qty": i["quantity"],
                            "spice": i["spice_level"], "price": i["unit_price"]} for i in cart["items"]]})
        conv.messages.append({"role": "user", "content": text})
        conv.messages = conv.messages[-MAX_HISTORY_MESSAGES:]
        while conv.messages and conv.messages[0]["role"] == "tool":
            conv.messages.pop(0)

        hint = ambiguity_hint(text, has_history=len(conv.messages) > 1, cart_empty=not cart.get("items"))
        turn_usage = Usage()
        searched = False
        added = False
        previewed = False
        nudges = 0
        wants_order = hint is None and not cart.get("items")
        for _step in range(config.GENIE_MAX_STEPS):
            msgs = [{"role": "system", "content": system}, *conv.messages]
            if hint:
                msgs.append({"role": "system", "content": "Hint: " + hint})
            completion = None
            async for kind, payload in self.llm.stream(msgs, tools):
                if kind == "text":
                    yield {"type": "text", "delta": payload}
                else:
                    completion = payload
            assert completion is not None
            turn_usage.add(completion.usage)
            conv.messages.append(completion.as_message())
            if not completion.tool_calls:
                nudge = None
                if nudges < 2 and hint is None:
                    if wants_order and not searched and not added:
                        nudge = ("Call search_restaurants now. Only mention dishes from the tool result. "
                                 "Then add the best safe match and call preview_order.")
                    elif added and not previewed and conv.pending is None:
                        nudge = "The cart has items. Call preview_order now and ask the user to reply yes."
                    elif searched and not added and wants_order:
                        nudge = ("Pick one dish from the search result, call add_to_cart, then preview_order. "
                                 "Do not invent a dish and do not ask which one.")
                if nudge:
                    nudges += 1
                    conv.messages.append({"role": "system", "content": nudge})
                    continue
                break
            hint = None
            for tc in completion.tool_calls:
                name = tc["name"]
                if name in HIDDEN_FROM_MODEL:
                    result = {"error": "[NOT_ALLOWED] Genie places orders itself after the user's explicit yes."}
                    yield {"type": "tool_call", "id": tc["id"], "name": name, "args": {}}
                    yield {"type": "tool_result", "id": tc["id"], "name": name, "ok": False,
                           "summary": "blocked: only the user's yes can place an order"}
                    conv.messages.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(result)})
                    continue
                args = self._guard_args(name, parse_args(tc["arguments"]), conv.constraints)
                yield {"type": "tool_call", "id": tc["id"], "name": name, "args": args}
                outcome = await self._call(client, name, args)
                yield {"type": "tool_result", "id": tc["id"], "name": name, "ok": outcome.ok,
                       "summary": self._summary(name, outcome)}
                if name == "search_restaurants":
                    searched = True
                if name in CART_MUTATIONS and outcome.ok:
                    added = True
                if name == "preview_order" and outcome.ok:
                    previewed = True
                if outcome.ok:
                    payload_for_model: dict[str, Any] = self._compact(name, outcome.data)
                    if name in CART_MUTATIONS:
                        conv.pending = None
                        yield {"type": "preview_cleared"}
                        yield {"type": "cart", "cart": outcome.data}
                        notes = self._cart_notes(conv, outcome.data)
                        if notes:
                            payload_for_model["genie_warning"] = notes
                    elif name == "preview_order":
                        self._set_pending(conv, outcome.data)
                        yield {"type": "preview", "preview": self._public_preview(outcome.data, conv)}
                    elif name in ("place_order", "cancel_order", "track_order"):
                        yield {"type": "order", "order": outcome.data}
                else:
                    payload_for_model = {"error": outcome.error}
                conv.messages.append({"role": "tool", "tool_call_id": tc["id"],
                                      "content": json.dumps(payload_for_model, ensure_ascii=False)})
        else:
            fallback = "\n\n(I took too many steps on that. Could you tell me a bit more specifically what you'd like?)"
            conv.messages.append({"role": "assistant", "content": fallback})
            yield {"type": "text", "delta": fallback}
        conv.usage.add(turn_usage)
        yield {"type": "done", "usage": turn_usage.__dict__, "cost_usd": round(turn_usage.cost_usd, 6)}

    @staticmethod
    def _summary(name: str, o: ToolOutcome) -> str:
        if not o.ok:
            return (o.error or "error")[:240]
        d = o.data or {}
        if name == "search_restaurants":
            rs = d.get("restaurants", [])
            top = ", ".join(r["name"] for r in rs[:3])
            extra = f"; {d['excluded_for_safety_count']} unsafe dishes hidden" if d.get("excluded_for_safety_count") else ""
            return f"{len(rs)} restaurant(s){': ' + top if top else ''}{extra}"
        if name == "get_menu":
            return f"{d['restaurant']['name']}: {d['allowed_count']}/{len(d['dishes'])} dishes allowed for you"
        if name in CART_MUTATIONS or name == "view_cart":
            return f"cart: {d.get('item_count', 0)} item(s), ₹{d.get('total', 0)}"
        if name == "preview_order":
            return f"preview ₹{d['total']}, ETA {d['eta_minutes']} min, confirmation held by Genie"
        if name in ("place_order", "track_order", "cancel_order"):
            return f"{d['order_id']}: {d['status']}"
        if name == "get_profile":
            return f"{d.get('city')}, diet {d.get('diet')}, allergens {d.get('allergens')}"
        return "ok"
