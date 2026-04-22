import json
import random

import redis.asyncio as aioredis

redis_client = aioredis.from_url("redis://localhost:6379", decode_responses=True)

ROOM_TTL = 3600


def keys(code: str):
    """Returns a namespace object for all keys belonging to a room."""
    return {
        "state": f"luckystack:room:{code}:state",
        "scores": f"luckystack:room:{code}:scores",
        "pile": f"luckystack:room:{code}:pile",
        "turn": f"luckystack:room:{code}:turn",
        "lock": f"luckystack:room:{code}:lock",
        "players": f"luckystack:room:{code}:players",
        "eliminated": f"luckystack:room:{code}:eliminated",
        "ready": f"luckystack:room:{code}:ready",
        "rematch": f"luckystack:room:{code}:rematch",
        "hand": lambda pid: f"luckystack:room:{code}:hand:{pid}",
        "channel": f"luckystack:channel:{code}",
    }


async def create_room(code: str, host_player_id: str) -> None:
    k = keys(code)
    await redis_client.hset(k["state"], mapping={"status": "waiting", "host": host_player_id})
    await redis_client.expire(k["state"], ROOM_TTL)
    await redis_client.rpush(k["players"], host_player_id)
    await redis_client.expire(k["players"], ROOM_TTL)


async def join_room(code: str, player_id: str) -> bool:
    k = keys(code)
    status = await redis_client.hget(k["state"], "status")
    if status != "waiting":
        return False
    await redis_client.rpush(k["players"], player_id)
    await redis_client.expire(k["players"], ROOM_TTL)
    return True


async def get_player_ids(code: str) -> list[str]:
    k = keys(code)
    return await redis_client.lrange(k["players"], 0, -1)


async def get_room_status(code: str) -> str | None:
    k = keys(code)
    return await redis_client.hget(k["state"], "status")


async def set_room_status(code: str, status: str) -> None:
    k = keys(code)
    await redis_client.hset(k["state"], "status", status)
    await redis_client.expire(k["state"], ROOM_TTL)


async def set_hand(code: str, player_id: str, cards: list[str]) -> None:
    k = keys(code)
    hand_key = k["hand"](player_id)
    await redis_client.delete(hand_key)
    if cards:
        await redis_client.rpush(hand_key, *cards)
    await redis_client.expire(hand_key, ROOM_TTL)


async def pop_top_card(code: str, player_id: str) -> str | None:
    k = keys(code)
    hand_key = k["hand"](player_id)
    return await redis_client.lpop(hand_key)


async def get_hand_size(code: str, player_id: str) -> int:
    k = keys(code)
    hand_key = k["hand"](player_id)
    return await redis_client.llen(hand_key)


async def add_cards_to_bottom(code: str, player_id: str, cards: list[str]) -> None:
    if not cards:
        return
    k = keys(code)
    hand_key = k["hand"](player_id)
    shuffled = cards[:]
    random.shuffle(shuffled)
    await redis_client.rpush(hand_key, *shuffled)
    await redis_client.expire(hand_key, ROOM_TTL)


async def push_to_pile(code: str, card: str) -> int:
    k = keys(code)
    length = await redis_client.rpush(k["pile"], card)
    await redis_client.expire(k["pile"], ROOM_TTL)
    return length


async def get_pile_top_two(code: str) -> list[str]:
    k = keys(code)
    return await redis_client.lrange(k["pile"], -2, -1)


async def drain_pile(code: str) -> list[str]:
    k = keys(code)
    all_cards = await redis_client.lrange(k["pile"], 0, -1)
    await redis_client.delete(k["pile"])
    return all_cards


async def get_pile_size(code: str) -> int:
    k = keys(code)
    return await redis_client.llen(k["pile"])


async def get_current_turn(code: str) -> str | None:
    k = keys(code)
    return await redis_client.get(k["turn"])


async def set_turn(code: str, player_id: str) -> None:
    k = keys(code)
    await redis_client.set(k["turn"], player_id, ex=ROOM_TTL)


async def eliminate_player(code: str, player_id: str) -> None:
    k = keys(code)
    await redis_client.sadd(k["eliminated"], player_id)
    await redis_client.expire(k["eliminated"], ROOM_TTL)


async def get_eliminated(code: str) -> set[str]:
    k = keys(code)
    members = await redis_client.smembers(k["eliminated"])
    return set(members)


async def is_eliminated(code: str, player_id: str) -> bool:
    k = keys(code)
    return bool(await redis_client.sismember(k["eliminated"], player_id))


async def acquire_lock(code: str, holder: str, ttl: int = 5) -> bool:
    k = keys(code)
    result = await redis_client.set(k["lock"], holder, nx=True, ex=ttl)
    return bool(result)


async def release_lock(code: str) -> None:
    k = keys(code)
    await redis_client.delete(k["lock"])


async def publish(code: str, message: dict) -> None:
    k = keys(code)
    await redis_client.publish(k["channel"], json.dumps(message))


async def get_pubsub(code: str) -> aioredis.client.PubSub:
    k = keys(code)
    pubsub = redis_client.pubsub()
    await pubsub.subscribe(k["channel"])
    return pubsub


async def increment_score(code: str, player_id: str, by: int = 1) -> None:
    k = keys(code)
    await redis_client.hincrby(k["scores"], player_id, by)
    await redis_client.expire(k["scores"], ROOM_TTL)


async def get_scores(code: str) -> dict:
    k = keys(code)
    return await redis_client.hgetall(k["scores"])


async def add_ready_player(code: str, player_id: str) -> None:
    k = keys(code)
    await redis_client.sadd(k["ready"], player_id)
    await redis_client.expire(k["ready"], ROOM_TTL)


async def get_ready_players(code: str) -> set[str]:
    k = keys(code)
    members = await redis_client.smembers(k["ready"])
    return set(members)


async def add_rematch_vote(code: str, player_id: str) -> None:
    k = keys(code)
    await redis_client.sadd(k["rematch"], player_id)
    await redis_client.expire(k["rematch"], ROOM_TTL)


async def get_rematch_votes(code: str) -> set[str]:
    k = keys(code)
    members = await redis_client.smembers(k["rematch"])
    return set(members)


async def clear_round_state(code: str, player_ids: list[str]) -> None:
    k = keys(code)
    delete_keys = [
        k["pile"],
        k["eliminated"],
        k["scores"],
        k["turn"],
        k["lock"],
        k["ready"],
        k["rematch"],
    ]
    delete_keys.extend([k["hand"](pid) for pid in player_ids])
    if delete_keys:
        await redis_client.delete(*delete_keys)
