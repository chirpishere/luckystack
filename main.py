import asyncio
import json
import random
import string
import uuid

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

import game
import redis_manager
from models import IncomingMessage, OutgoingMessage

app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")

MAX_PLAYERS = 6


def generate_room_code() -> str:
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=4))


class RoomRequest(BaseModel):
    player_name: str | None = None


async def send_error(websocket: WebSocket, message: str) -> None:
    await websocket.send_text(OutgoingMessage(type="error", message=message).model_dump_json())


async def get_hand_sizes(code: str, player_ids: list[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for pid in player_ids:
        result[pid] = await redis_manager.get_hand_size(code, pid)
    return result


async def publish_game_over_if_needed(code: str, player_ids: list[str]) -> bool:
    status = await redis_manager.get_room_status(code)
    if status != "playing":
        return False

    eliminated = await redis_manager.get_eliminated(code)
    active = [pid for pid in player_ids if pid not in eliminated]
    if len(active) != 1:
        return False

    winner_id = active[0]
    await redis_manager.set_room_status(code, "finished")
    scores = await redis_manager.get_scores(code)
    if not scores:
        scores = await get_hand_sizes(code, player_ids)

    await redis_manager.publish(
        code,
        {
            "type": "game_over",
            "winner_id": winner_id,
            "final_scores": scores,
        },
    )
    return True


@app.get("/")
async def index() -> HTMLResponse:
    with open("static/index.html", "r", encoding="utf-8") as html_file:
        return HTMLResponse(content=html_file.read())


@app.post("/create-room")
async def create_room(_: RoomRequest):
    player_id = str(uuid.uuid4())

    for _attempt in range(20):
        room_code = generate_room_code()
        status = await redis_manager.get_room_status(room_code)
        if status is None:
            await redis_manager.create_room(room_code, player_id)
            return {"room_code": room_code, "player_id": player_id}

    raise HTTPException(status_code=500, detail="Could not allocate unique room code")


@app.post("/join-room/{code}")
async def join_room(code: str, _: RoomRequest):
    status = await redis_manager.get_room_status(code)
    if status is None:
        raise HTTPException(status_code=404, detail="Room not found")
    if status != "waiting":
        raise HTTPException(status_code=400, detail="Game already started")

    player_ids = await redis_manager.get_player_ids(code)
    if len(player_ids) >= MAX_PLAYERS:
        raise HTTPException(status_code=400, detail="Room is full")

    player_id = str(uuid.uuid4())
    joined = await redis_manager.join_room(code, player_id)
    if not joined:
        raise HTTPException(status_code=400, detail="Could not join room")

    return {"player_id": player_id}


@app.get("/room/{code}/state")
async def room_state(code: str):
    status = await redis_manager.get_room_status(code)
    if status is None:
        raise HTTPException(status_code=404, detail="Room not found")

    player_count = len(await redis_manager.get_player_ids(code))
    pile_size = await redis_manager.get_pile_size(code)
    current_turn = await redis_manager.get_current_turn(code)

    return {
        "status": status,
        "player_count": player_count,
        "pile_size": pile_size,
        "current_turn": current_turn,
    }


async def handle_ready(room_code: str, player_id: str, websocket: WebSocket) -> None:
    try:
        await redis_manager.add_ready_player(room_code, player_id)
        player_ids = await redis_manager.get_player_ids(room_code)
        ready_players = await redis_manager.get_ready_players(room_code)

        if len(player_ids) < 2:
            await send_error(websocket, "At least 2 players are required")
            return

        if len(ready_players) == len(player_ids):
            deck = game.generate_deck()
            dealt = game.deal_cards(deck, len(player_ids))
            for idx, pid in enumerate(player_ids):
                await redis_manager.set_hand(room_code, pid, dealt[idx])

            await redis_manager.set_room_status(room_code, "playing")
            await redis_manager.set_turn(room_code, player_ids[0])
            await redis_manager.publish(
                room_code,
                {
                    "type": "game_start",
                    "hand_size": len(dealt[0]),
                    "player_count": len(player_ids),
                    "first_player_id": player_ids[0],
                    "player_ids": player_ids,
                },
            )
        else:
            await redis_manager.publish(
                room_code,
                {
                    "type": "waiting",
                    "message": "Waiting for players to be ready",
                    "players_joined": len(ready_players),
                    "players_needed": len(player_ids),
                },
            )
    except Exception:
        await send_error(websocket, "Redis error while processing ready")


async def handle_play_card(room_code: str, player_id: str, websocket: WebSocket) -> None:
    locked = False
    try:
        status = await redis_manager.get_room_status(room_code)
        if status != "playing":
            await send_error(websocket, "Game is not currently in playing state")
            return

        current_turn = await redis_manager.get_current_turn(room_code)
        if current_turn != player_id:
            await send_error(websocket, "Not your turn")
            return

        locked = await redis_manager.acquire_lock(room_code, player_id)
        if not locked:
            await send_error(websocket, "Turn resolution in progress, retry")
            return

        card = await redis_manager.pop_top_card(room_code, player_id)
        if card is None:
            await redis_manager.eliminate_player(room_code, player_id)
            await redis_manager.release_lock(room_code)
            locked = False

            player_ids = await redis_manager.get_player_ids(room_code)
            eliminated = await redis_manager.get_eliminated(room_code)
            remaining = len([pid for pid in player_ids if pid not in eliminated])

            await redis_manager.publish(
                room_code,
                {
                    "type": "eliminated",
                    "player_id": player_id,
                    "remaining_players": remaining,
                },
            )

            if remaining > 0:
                next_turn = game.get_next_turn(player_ids, player_id, eliminated)
                await redis_manager.set_turn(room_code, next_turn)

            await publish_game_over_if_needed(room_code, player_ids)
            return

        pile_size = await redis_manager.push_to_pile(room_code, card)
        top_two = await redis_manager.get_pile_top_two(room_code)

        player_ids = await redis_manager.get_player_ids(room_code)
        eliminated = await redis_manager.get_eliminated(room_code)

        if len(top_two) < 2 or not game.is_suit_match(top_two[-2], top_two[-1]):
            next_turn = game.get_next_turn(player_ids, player_id, eliminated)
            await redis_manager.set_turn(room_code, next_turn)
            hand_sizes = await get_hand_sizes(room_code, player_ids)

            await redis_manager.release_lock(room_code)
            locked = False

            await redis_manager.publish(
                room_code,
                {
                    "type": "card_played",
                    "player_id": player_id,
                    "card": card,
                    "pile_size": pile_size,
                    "top_two": top_two,
                    "next_turn_player_id": next_turn,
                    "hand_sizes": hand_sizes,
                },
            )

            just_played_size = await redis_manager.get_hand_size(room_code, player_id)
            if just_played_size == 0 and player_id not in eliminated:
                await redis_manager.eliminate_player(room_code, player_id)
                eliminated = await redis_manager.get_eliminated(room_code)
                remaining = len([pid for pid in player_ids if pid not in eliminated])

                await redis_manager.publish(
                    room_code,
                    {
                        "type": "eliminated",
                        "player_id": player_id,
                        "remaining_players": remaining,
                    },
                )

                current_turn = await redis_manager.get_current_turn(room_code)
                if current_turn == player_id and remaining > 0:
                    next_turn = game.get_next_turn(player_ids, player_id, eliminated)
                    await redis_manager.set_turn(room_code, next_turn)

            await publish_game_over_if_needed(room_code, player_ids)
            return

        won_cards = await redis_manager.drain_pile(room_code)
        await redis_manager.add_cards_to_bottom(room_code, player_id, won_cards)
        await redis_manager.increment_score(room_code, player_id, by=len(won_cards))
        await redis_manager.set_turn(room_code, player_id)

        hand_sizes = await get_hand_sizes(room_code, player_ids)

        await redis_manager.release_lock(room_code)
        locked = False

        await redis_manager.publish(
            room_code,
            {
                "type": "pile_won",
                "winner_id": player_id,
                "cards_won": len(won_cards),
                "hand_sizes": hand_sizes,
                "next_turn_player_id": player_id,
            },
        )

        for pid in player_ids:
            if pid == player_id:
                continue
            if pid in eliminated:
                continue
            hand_size = await redis_manager.get_hand_size(room_code, pid)
            if hand_size == 0:
                await redis_manager.eliminate_player(room_code, pid)
                eliminated = await redis_manager.get_eliminated(room_code)
                remaining = len([pp for pp in player_ids if pp not in eliminated])
                await redis_manager.publish(
                    room_code,
                    {
                        "type": "eliminated",
                        "player_id": pid,
                        "remaining_players": remaining,
                    },
                )

        await publish_game_over_if_needed(room_code, player_ids)
    except Exception:
        await send_error(websocket, "Redis error while processing play")
    finally:
        if locked:
            await redis_manager.release_lock(room_code)


async def handle_rematch(room_code: str, player_id: str, websocket: WebSocket) -> None:
    try:
        status = await redis_manager.get_room_status(room_code)
        if status != "finished":
            return

        await redis_manager.add_rematch_vote(room_code, player_id)
        player_ids = await redis_manager.get_player_ids(room_code)
        eliminated = await redis_manager.get_eliminated(room_code)
        remaining_players = [pid for pid in player_ids if pid not in eliminated]

        votes = await redis_manager.get_rematch_votes(room_code)
        if all(pid in votes for pid in remaining_players):
            await redis_manager.clear_round_state(room_code, player_ids)
            await redis_manager.set_room_status(room_code, "waiting")
            await redis_manager.publish(room_code, {"type": "rematch_starting"})
    except Exception:
        await send_error(websocket, "Redis error while processing rematch")


@app.websocket("/ws/{room_code}/{player_id}")
async def websocket_endpoint(websocket: WebSocket, room_code: str, player_id: str):
    await websocket.accept()

    player_ids = await redis_manager.get_player_ids(room_code)
    if player_id not in player_ids:
        await send_error(websocket, "Player is not part of this room")
        await websocket.close(code=1008)
        return

    async def receive_task() -> None:
        while True:
            raw = await websocket.receive_text()
            try:
                payload = json.loads(raw)
                incoming = IncomingMessage.model_validate(payload)
            except (json.JSONDecodeError, ValidationError):
                await send_error(websocket, "Invalid message format")
                continue

            if incoming.type == "ready":
                await handle_ready(room_code, player_id, websocket)
            elif incoming.type == "play_card":
                await handle_play_card(room_code, player_id, websocket)
            elif incoming.type == "rematch":
                await handle_rematch(room_code, player_id, websocket)
            else:
                await send_error(websocket, f"Unknown message type: {incoming.type}")

    async def pubsub_task() -> None:
        pubsub = await redis_manager.get_pubsub(room_code)
        try:
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.01)
                if message and message.get("type") == "message":
                    await websocket.send_text(message["data"])
                await asyncio.sleep(0.01)
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()

    try:
        await asyncio.gather(receive_task(), pubsub_task())
    except WebSocketDisconnect:
        try:
            await redis_manager.publish(
                room_code,
                {
                    "type": "player_disconnected",
                    "player_id": player_id,
                },
            )

            status = await redis_manager.get_room_status(room_code)
            if status == "playing":
                await redis_manager.eliminate_player(room_code, player_id)

                current_turn = await redis_manager.get_current_turn(room_code)
                player_ids = await redis_manager.get_player_ids(room_code)
                eliminated = await redis_manager.get_eliminated(room_code)

                if current_turn == player_id and len(player_ids) > len(eliminated):
                    next_turn = game.get_next_turn(player_ids, player_id, eliminated)
                    await redis_manager.set_turn(room_code, next_turn)

                await publish_game_over_if_needed(room_code, player_ids)
        except Exception:
            # Best-effort cleanup on disconnect.
            pass
