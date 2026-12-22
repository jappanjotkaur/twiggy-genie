import asyncio
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Header
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agent.genie import Genie, store
from app.api import user_id_for_header
from app.services.auth import bearer_from_header

log = logging.getLogger("twiggy.chat")
router = APIRouter(prefix="/api/chat")


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


@router.post("")
async def chat(body: ChatIn, authorization: Annotated[str | None, Header()] = None) -> StreamingResponse:
    """Streams Genie's reply as server-sent events: text deltas, tool calls/results, cart, preview, order."""
    user_id = await asyncio.to_thread(user_id_for_header, authorization)
    token = bearer_from_header(authorization)
    conv = store.get_or_create(user_id, body.conversation_id)

    async def stream():
        yield _sse({"type": "start", "conversation_id": conv.id})
        try:
            genie = Genie(token)
            async for event in genie.run_turn(conv, body.message):
                yield _sse(event)
        except Exception as e:
            log.exception("chat turn failed")
            yield _sse({"type": "error", "message": f"Genie hit an error: {e}"})
            yield _sse({"type": "done"})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/reset")
async def reset(body: dict, authorization: Annotated[str | None, Header()] = None) -> dict:
    user_id = await asyncio.to_thread(user_id_for_header, authorization)
    if body.get("conversation_id"):
        store.drop(body["conversation_id"], user_id)
    return {"ok": True}
