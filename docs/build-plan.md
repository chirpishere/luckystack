# LuckyStack — Agent Build Plan

## Prime Directive
You are building **LuckyStack**, a real-time multiplayer card game (Bhikar LuckyStack) using FastAPI, Redis, and WebSockets. This document is your complete specification. Build every file exactly as described. Do not add libraries not listed here. Do not skip steps. After each file, verify it before moving on.

---

## Constraints & Rules
- Language: Python 3.11+
- No external CSS frameworks. No JS frameworks. No build tools.
- Frontend is a **single HTML file** with embedded `<style>` and `<script>`.
- All game state lives in Redis. The FastAPI server must be stateless.
- All inter-client communication goes through Redis Pub/Sub. Never broadcast directly from WebSocket handler to another WebSocket handler.
- Use `async`/`await` throughout. No blocking calls anywhere.
- Every Redis key must have a TTL of 3600 seconds set on creation.
- Never import from a file that hasn't been created yet.

---

## Target File Tree
```
luckystack/
├── main.py
├── game.py
├── redis_manager.py
├── models.py
├── static/
│   └── index.html
├── requirements.txt
└── README.md
```

---

## Step 0 — Environment Bootstrap

### 0.1 Create project directory
```bash
mkdir luckystack && cd luckystack
mkdir static
```

### 0.2 Create `requirements.txt`
```
fastapi
uvicorn[standard]
redis[asyncio]
pydantic
```

### 0.3 Install dependencies
```bash
pip install -r requirements.txt
```

### 0.4 Verify Redis is running
```bash
redis-cli ping
# Expected: PONG
```
If Redis is not running, start it with `redis-server` before proceeding.

---

## Step 1 — `models.py`

**Purpose:** Pydantic models for all WebSocket messages. Build this first because every other file imports from it.

### 1.1 Incoming message types (Client → Server)

| `type` value | When sent |
|---|---|
| `ready` | Player signals they are ready to start |
| `play_card` | Player plays their top card into the pile |
| `rematch` | Player requests a rematch after game over |

### 1.2 Outgoing message types (Server → Client)

| `type` value | Fields | When sent |
|---|---|---|
| `waiting` | `message: str`, `players_joined: int`, `players_needed: int` | After joining, while room not full |
| `game_start` | `hand_size: int`, `player_count: int`, `your_turn: bool` | When all players ready |
| `card_played` | `player_id: str`, `card: str`, `pile_size: int`, `top_two: list[str]`, `your_turn: bool`, `your_hand_size: int` | After every card play |
| `pile_won` | `winner_id: str`, `cards_won: int`, `your_hand_size: int`, `your_turn: bool` | When suit match triggers |
| `eliminated` | `player_id: str`, `remaining_players: int` | When a player runs out of cards |
| `game_over` | `winner_id: str`, `final_scores: dict` | When one player holds all cards |
| `error` | `message: str` | On invalid action |
| `player_disconnected` | `player_id: str` | When a player's WebSocket drops |

### 1.3 Implementation

```python
# models.py
from pydantic import BaseModel
from typing import Optional, Any

class IncomingMessage(BaseModel):
    type: str
    data: Optional[Any] = None

class OutgoingMessage(BaseModel):
    type: str
    model_config = {"extra": "allow"}
```

Keep models minimal. Use `model_config = {"extra": "allow"}` so extra fields can be added when constructing outgoing messages without subclassing for every type.

### 1.4 Verification
```python
from models import IncomingMessage, OutgoingMessage
m = IncomingMessage(type="play_card")
assert m.type == "play_card"
print("models.py OK")
```

---

## Step 2 — `game.py`

**Purpose:** Pure game logic. No Redis. No FastAPI. No I/O. Fully testable in isolation.

### 2.1 Card Representation
Cards are strings in the format `"{rank}{suit_symbol}"`, e.g.:
- `"A♠"`, `"K♥"`, `"7♦"`, `"3♣"`

Suits: `♠ ♥ ♦ ♣`
Ranks: `A 2 3 4 5 6 7 8 9 10 J Q K`

### 2.2 Rank Values (for future tiebreak use — not needed for core rules)
```python
RANK_VALUES = {
    "A": 14, "K": 13, "Q": 12, "J": 11,
    "10": 10, "9": 9, "8": 8, "7": 7,
    "6": 6, "5": 5, "4": 4, "3": 3, "2": 2
}
```

### 2.3 Functions to implement

#### `generate_deck() -> list[str]`
- Returns a shuffled list of 52 card strings.
- Use `random.shuffle`.

#### `deal_cards(deck: list[str], num_players: int) -> dict[int, list[str]]`
- Takes the full deck and number of players.
- Deals cards round-robin.
- Returns `{player_index: [card, card, ...]}`.
- Cards are dealt as evenly as possible; if 52 is not divisible evenly, earlier players get one extra card.

#### `get_suit(card: str) -> str`
- Extracts the suit symbol from a card string.
- `get_suit("K♥")` returns `"♥"`.
- The suit is always the **last character** of the card string.

#### `is_suit_match(card1: str, card2: str) -> bool`
- Returns `True` if both cards share the same suit.
- `is_suit_match("K♥", "7♥")` returns `True`.
- `is_suit_match("K♥", "7♠")` returns `False`.

#### `get_next_turn(player_ids: list[str], current_id: str, eliminated: set[str]) -> str`
- Returns the next player_id in rotation, skipping eliminated players.
- Wraps around (circular).
- If only one player remains and they are not eliminated, return that player.

### 2.4 Verification
```python
from game import generate_deck, deal_cards, get_suit, is_suit_match, get_next_turn

deck = generate_deck()
assert len(deck) == 52
assert len(set(deck)) == 52  # no duplicates

hands = deal_cards(deck, 4)
assert sum(len(h) for h in hands.values()) == 52

assert get_suit("K♥") == "♥"
assert get_suit("10♠") == "♠"
assert is_suit_match("K♥", "7♥") == True
assert is_suit_match("K♥", "7♠") == False

players = ["p1", "p2", "p3", "p4"]
assert get_next_turn(players, "p1", set()) == "p2"
assert get_next_turn(players, "p4", set()) == "p1"
assert get_next_turn(players, "p1", {"p2", "p3"}) == "p4"
print("game.py OK")
```

---

## Step 3 — `redis_manager.py`

**Purpose:** All Redis operations in one place. FastAPI never calls `redis` directly — it always goes through this module.

### 3.1 Redis Connection Setup
```python
import redis.asyncio as aioredis

redis_client = aioredis.from_url("redis://localhost:6379", decode_responses=True)
```
Use a single module-level client. Do not create per-request connections.

### 3.2 TTL Constant
```python
ROOM_TTL = 3600  # seconds
```
Every key written to Redis must call `await redis_client.expire(key, ROOM_TTL)` after creation, or use `EX=ROOM_TTL` in SET commands.

### 3.3 Key Builder — implement this helper first
```python
def keys(code: str):
    """Returns a namespace object for all keys belonging to a room."""
    return {
        "state":     f"luckystack:room:{code}:state",
        "scores":    f"luckystack:room:{code}:scores",
        "pile":      f"luckystack:room:{code}:pile",
        "turn":      f"luckystack:room:{code}:turn",
        "lock":      f"luckystack:room:{code}:lock",
        "players":   f"luckystack:room:{code}:players",
        "eliminated":f"luckystack:room:{code}:eliminated",
        "hand":      lambda pid: f"luckystack:room:{code}:hand:{pid}",
        "channel":   f"luckystack:channel:{code}",
    }
```

### 3.4 Functions to implement

#### Room Management
```python
async def create_room(code: str, host_player_id: str) -> None
```
- HSET `state` key with fields: `status=waiting`, `host=host_player_id`
- RPUSH player_id to `players` list
- Set TTL on all created keys

```python
async def join_room(code: str, player_id: str) -> bool
```
- Check if room exists and `status == "waiting"`
- RPUSH player_id to `players` list
- Return `True` on success, `False` if room not found or not in waiting state

```python
async def get_player_ids(code: str) -> list[str]
```
- LRANGE `players` key, return full list

```python
async def get_room_status(code: str) -> str | None
```
- HGET `state` key, field `status`

```python
async def set_room_status(code: str, status: str) -> None
```
- HSET `state` key, field `status` to given value
- Refresh TTL

#### Hand Management
```python
async def set_hand(code: str, player_id: str, cards: list[str]) -> None
```
- Delete existing hand key if present
- RPUSH all cards into `hand:{player_id}` list
- Set TTL

```python
async def pop_top_card(code: str, player_id: str) -> str | None
```
- LPOP from `hand:{player_id}` list
- Returns card string or None if hand is empty

```python
async def get_hand_size(code: str, player_id: str) -> int
```
- LLEN of `hand:{player_id}` key

```python
async def add_cards_to_bottom(code: str, player_id: str, cards: list[str]) -> None
```
- RPUSH all cards to `hand:{player_id}` (adds to bottom/right of list)
- Shuffle cards before pushing — winner gets a random order, not the pile order
- Set TTL

#### Pile Management
```python
async def push_to_pile(code: str, card: str) -> int
```
- RPUSH card to `pile` list
- Set TTL
- Returns new pile length

```python
async def get_pile_top_two(code: str) -> list[str]
```
- LRANGE `pile` key from index -2 to -1
- Returns up to 2 most recently played cards (latest is last)

```python
async def drain_pile(code: str) -> list[str]
```
- LRANGE full pile (0, -1) to get all cards
- DEL pile key
- Returns list of cards (to be given to winner)

```python
async def get_pile_size(code: str) -> int
```
- LLEN of `pile` key

#### Turn Management
```python
async def get_current_turn(code: str) -> str | None
```
- GET `turn` key

```python
async def set_turn(code: str, player_id: str) -> None
```
- SET `turn` key to player_id with EX=ROOM_TTL

#### Elimination
```python
async def eliminate_player(code: str, player_id: str) -> None
```
- SADD `eliminated` set with player_id
- Set TTL on eliminated key

```python
async def get_eliminated(code: str) -> set[str]
```
- SMEMBERS `eliminated` key
- Return as Python set

```python
async def is_eliminated(code: str, player_id: str) -> bool
```
- SISMEMBER `eliminated` key

#### Mutual Exclusion (Distributed Lock)
```python
async def acquire_lock(code: str, holder: str, ttl: int = 5) -> bool
```
- Use `SET key value NX EX ttl` (atomic SETNX with expiry)
- Returns `True` if lock acquired, `False` if already held
- `holder` is stored as the value (for debugging)

```python
async def release_lock(code: str) -> None
```
- DEL `lock` key

#### Pub/Sub
```python
async def publish(code: str, message: dict) -> None
```
- JSON-serialise the message dict
- PUBLISH to `channel:{code}`

```python
async def get_pubsub(code: str) -> aioredis.client.PubSub
```
- Create and return a Pub/Sub object subscribed to `channel:{code}`
- Do not share Pub/Sub objects across coroutines — each WebSocket connection gets its own

#### Scores
```python
async def increment_score(code: str, player_id: str, by: int = 1) -> None
```
- HINCRBY `scores` key, field player_id, by amount
- Set TTL

```python
async def get_scores(code: str) -> dict
```
- HGETALL `scores` key

### 3.5 Verification
```python
import asyncio
from redis_manager import (
    create_room, join_room, get_player_ids,
    set_hand, pop_top_card, get_hand_size,
    push_to_pile, get_pile_top_two, drain_pile,
    acquire_lock, release_lock, get_scores
)

async def test():
    await create_room("TEST", "p1")
    await join_room("TEST", "p2")
    ids = await get_player_ids("TEST")
    assert "p1" in ids and "p2" in ids

    await set_hand("TEST", "p1", ["A♠", "K♥", "7♦"])
    assert await get_hand_size("TEST", "p1") == 3
    card = await pop_top_card("TEST", "p1")
    assert card == "A♠"
    assert await get_hand_size("TEST", "p1") == 2

    await push_to_pile("TEST", "7♥")
    await push_to_pile("TEST", "K♥")
    top = await get_pile_top_two("TEST")
    assert top == ["7♥", "K♥"]
    pile = await drain_pile("TEST")
    assert len(pile) == 2

    assert await acquire_lock("TEST", "p1") == True
    assert await acquire_lock("TEST", "p2") == False
    await release_lock("TEST")
    assert await acquire_lock("TEST", "p2") == True
    await release_lock("TEST")

    print("redis_manager.py OK")

asyncio.run(test())
```

---

## Step 4 — `main.py`

**Purpose:** FastAPI application. HTTP endpoints + WebSocket handler. All game coordination logic lives here, using `game.py` and `redis_manager.py`.

### 4.1 App Setup
```python
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
import asyncio, json, random, string

app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")
```

### 4.2 Room Code Generator
```python
def generate_room_code() -> str:
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
```

### 4.3 HTTP Endpoints

#### `POST /create-room`
```
Body: { "player_name": "optional display name" }
Response: { "room_code": "XK92", "player_id": "uuid4 string" }
```
- Generate a room code and player_id (use `uuid.uuid4()` as string)
- Call `redis_manager.create_room(code, player_id)`
- Return room_code and player_id

#### `POST /join-room/{code}`
```
Body: { "player_name": "optional display name" }
Response: { "player_id": "uuid4 string" }
Error: 404 if room not found, 400 if room is full or game already started
```
- Check room exists and is in `waiting` status
- Check player count is less than 6 (max players)
- Generate player_id, call `redis_manager.join_room(code, player_id)`
- Return player_id

#### `GET /room/{code}/state`
```
Response: {
    "status": "waiting"|"playing"|"finished",
    "player_count": int,
    "pile_size": int,
    "current_turn": str
}
```
- Polling fallback endpoint for clients that cannot maintain WebSocket

### 4.4 WebSocket Handler

#### Signature
```python
@app.websocket("/ws/{room_code}/{player_id}")
async def websocket_endpoint(websocket: WebSocket, room_code: str, player_id: str):
```

#### Internal Structure
The WebSocket handler must run **two concurrent tasks**:
1. `receive_task` — listens for messages from this client
2. `pubsub_task` — listens to Redis Pub/Sub and forwards broadcasts to this client

Use `asyncio.gather` or `asyncio.create_task` with cancellation on disconnect.

```python
async def receive_task():
    # loop: await websocket.receive_text() → handle message

async def pubsub_task():
    # loop: await pubsub.get_message() → forward to websocket
    # use asyncio.sleep(0.01) between polls to avoid busy-wait

try:
    await asyncio.gather(receive_task(), pubsub_task())
except WebSocketDisconnect:
    # handle cleanup
```

#### Message Routing (receive_task)

Parse incoming JSON. Route by `type`:

```
"ready"     → call handle_ready(room_code, player_id, websocket)
"play_card" → call handle_play_card(room_code, player_id, websocket)
"rematch"   → call handle_rematch(room_code, player_id, websocket)
default     → send error message back to this client only
```

### 4.5 Game Handlers

#### `handle_ready(room_code, player_id, websocket)`
1. Mark this player as ready in Redis (use a `ready` set key, same TTL pattern).
2. Get all player IDs.
3. If all players are ready AND player count >= 2:
   - Generate and shuffle deck via `game.generate_deck()`
   - Deal cards via `game.deal_cards(deck, player_count)`
   - Store each hand via `redis_manager.set_hand()`
   - Set room status to `"playing"`
   - Set first turn to `player_ids[0]`
   - Publish `game_start` to channel with `hand_size` and `player_count`
   - **Note:** `your_turn` field is personalised — it cannot be broadcast uniformly. Send `game_start` broadcast with general info, then send a separate `your_turn` message directly to the first player's WebSocket. Since Pub/Sub is a broadcast, the `your_turn` personalisation must be handled client-side by comparing `player_id` in the message to the client's own `player_id`.
   - Include `first_player_id` in the `game_start` broadcast so each client can determine locally if it's their turn.
4. If not all ready, publish `waiting` message with current ready count.

#### `handle_play_card(room_code, player_id, websocket)`
This is the critical handler. It must be atomic with respect to the lock.

```
1. Check room status == "playing" — send error if not
2. Check current turn == player_id — send error if not player's turn
3. Acquire distributed lock (redis_manager.acquire_lock)
   → If lock not acquired, send error "Turn resolution in progress, retry"
4. Pop top card from player's hand
   → If None (hand empty), release lock, handle elimination (see below)
5. Push card to pile
6. Get top two cards from pile
7. Check is_suit_match on top two cards
   ├── NO MATCH:
   │   a. Determine next turn via game.get_next_turn()
   │   b. Set new turn in Redis
   │   c. Release lock
   │   d. Publish "card_played" broadcast with:
   │      { type, player_id, card, pile_size, top_two,
   │        next_turn_player_id, hand_sizes: {pid: size, ...} }
   └── MATCH (suit match — player wins pile):
       a. Drain pile → get all cards
       b. Add drained cards to winner's hand (shuffled)
       c. Set turn back to winner (they go again)
       d. Release lock
       e. Publish "pile_won" broadcast with:
          { type, winner_id, cards_won, hand_sizes: {pid: size, ...} }
       f. Check if any OTHER players now have 0 cards → eliminate them
       g. Check if game over (only 1 player not eliminated)
          → If yes, publish "game_over" with winner_id and scores
8. After broadcasting, check if the player who just played now has 0 cards
   (edge case: they played their last card into a non-matching pile)
   → If so, eliminate them and broadcast "eliminated"
   → Then advance turn to next non-eliminated player
```

#### `handle_rematch(room_code, player_id, websocket)`
1. Track rematch votes (use a `rematch` set key in Redis).
2. When all remaining (non-eliminated) original players vote:
   - Delete pile, hands, eliminated set, scores, turn, lock, ready set, rematch set.
   - Set status back to `"waiting"`.
   - Publish `"rematch_starting"` to channel.
   - Each client will then re-send `"ready"` to start fresh.

#### Disconnect Handling
```python
# In the except WebSocketDisconnect block:
# 1. Publish "player_disconnected" to the channel
# 2. If game was in progress, eliminate the player
# 3. Advance turn if it was their turn
# 4. Check for game over condition
```

### 4.6 Pub/Sub Task Implementation Detail

```python
async def pubsub_task():
    pubsub = await redis_manager.get_pubsub(room_code)
    try:
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.01)
            if message and message["type"] == "message":
                await websocket.send_text(message["data"])
            await asyncio.sleep(0.01)
    finally:
        await pubsub.unsubscribe()
        await pubsub.aclose()
```

---

## Step 5 — `static/index.html`

**Purpose:** Single-file frontend. No frameworks. No build tools.

### 5.1 Layout Structure

```
┌─────────────────────────────────────┐
│         LUCKYSTACK  🃏                   │  ← Title bar
├─────────────────────────────────────┤
│  Room: XK92        Players: 2/4     │  ← Status bar
├──────────────┬──────────────────────┤
│              │                      │
│   CENTRAL    │   YOUR HAND          │
│    PILE      │                      │
│  [pile area] │  [card count badge]  │
│              │  [play card button]  │
│  Last 2 cards│                      │
│  shown       │  Hand: 26 cards      │
│              │                      │
├──────────────┴──────────────────────┤
│  EVENT LOG (scrollable, last 10)    │  ← Game feed
└─────────────────────────────────────┘
```

### 5.2 Screens / States

The frontend has three distinct screens toggled by showing/hiding `div` elements:

**Screen 1: Lobby** (`id="screen-lobby"`)
- Input field for Room Code (leave blank to create new room)
- Input field for Player Name (optional)
- Single "Join / Create" button
- On click: if room code empty → POST `/create-room`, else POST `/join-room/{code}`
- Store `player_id` and `room_code` in JS variables
- Show received room code prominently ("Share this code: XK92")
- Show "Ready" button → sends `{ type: "ready" }` over WebSocket

**Screen 2: Game** (`id="screen-game"`)
- Shown after `game_start` message received
- Pile area: shows top 2 cards as large card visuals
- Pile counter: "Pile: N cards"
- Play Card button: sends `{ type: "play_card" }` — disabled when not player's turn
- Your Hand counter: "Your hand: N cards"
- Hand size bars for all players (visual indicator)
- Event log: append-only feed of recent events
- Eliminated players shown with ~~strikethrough~~

**Screen 3: Game Over** (`id="screen-gameover"`)
- Large winner announcement ("👑 Player X is the LuckyStack!")
- Final hand sizes listed
- "Play Again" button → sends `{ type: "rematch" }`

### 5.3 WebSocket Message Handlers (JS)

Implement a `switch (message.type)` dispatcher:

```javascript
switch (msg.type) {
    case "waiting":          // update lobby player count display
    case "game_start":       // switch to game screen, set hand_size, check first_player_id
    case "card_played":      // update pile display, update hand sizes, enable/disable play button
    case "pile_won":         // flash winner highlight, update hand sizes, play sound (optional)
    case "eliminated":       // mark player as eliminated in UI
    case "game_over":        // switch to game over screen
    case "error":            // show error toast (auto-dismiss after 3s)
    case "player_disconnected": // show disconnection notice in event log
}
```

### 5.4 Card Visual Rendering

Render cards as styled `div` elements:
- ♠ ♣ → black (`#1a1a2e`)
- ♥ ♦ → red (`#c0392b`)
- Show rank and suit symbol
- CSS class `card` with border-radius, box-shadow, white background

```javascript
function renderCard(cardStr) {
    const suit = cardStr.slice(-1);
    const rank = cardStr.slice(0, -1);
    const isRed = suit === "♥" || suit === "♦";
    return `<div class="card ${isRed ? 'red' : 'black'}">
                <span class="rank">${rank}</span>
                <span class="suit">${suit}</span>
            </div>`;
}
```

### 5.5 Turn Indication
- When `card_played.next_turn_player_id === my_player_id`: enable play button, highlight with pulse animation
- Otherwise: disable play button, show "Waiting for [player]..."

### 5.6 Event Log
- Keep last 15 events
- Each event is a single line, prepended with a timestamp
- Colour-code by event type:
  - pile_won → green
  - eliminated → orange
  - card_played → default
  - error → red

---

## Step 6 — Integration Testing

Perform these tests manually (or with two browser tabs) after all files are built.

### Test 6.1 — Room Creation and Joining
```
1. POST /create-room → get room_code and player_id_1
2. POST /join-room/{code} → get player_id_2
3. GET /room/{code}/state → verify status = "waiting", player_count = 2
```

### Test 6.2 — Game Start
```
1. Open WS /ws/{code}/{player_id_1}
2. Open WS /ws/{code}/{player_id_2}
3. Both send { "type": "ready" }
4. Both should receive game_start message
5. Verify hand_size = 26 for each player
```

### Test 6.3 — Card Play and Turn Rotation
```
1. First player sends { "type": "play_card" } → expect card_played broadcast
2. Second player sends { "type": "play_card" } → expect card_played broadcast
3. First player tries to play out of turn → expect error message
```

### Test 6.4 — Suit Match (Pile Win)
```
1. Play cards until a suit match occurs naturally, OR
2. Manually set pile in Redis to have a known card as top,
   then pop a matching-suit card from a player's hand.
3. Expect pile_won broadcast to both players
4. Verify winner's hand size increased by pile size
```

### Test 6.5 — Disconnection
```
1. Start a game with 2 players
2. Forcibly close one WebSocket connection
3. Remaining player should receive player_disconnected event
4. Verify game handles the disconnection gracefully
```

### Test 6.6 — Redis Key Expiry
```
1. Create a room, verify keys exist in Redis
2. Manually set TTL to 5 seconds: redis-cli EXPIRE luckystack:room:TEST:state 5
3. Wait 6 seconds
4. Verify all keys are gone: redis-cli KEYS luckystack:room:TEST:*
```

---

## Step 7 — Edge Cases to Handle

These must be accounted for in the code, not left as future work.

| Edge Case | How to Handle |
|---|---|
| Player plays when it's not their turn | Check turn key before acquiring lock; send error |
| Lock already held when play arrives | Return error "retry", do not block |
| Player's hand is empty when they try to play | Trigger elimination before popping |
| All players disconnect mid-game | TTL handles cleanup; no action needed |
| Only 1 player in room, sends ready | Require minimum 2 players; send error |
| Pile has 0 or 1 card when checking match | `is_suit_match` requires 2 cards; guard with `len(top_two) < 2` check |
| Rematch before game_over | Ignore rematch votes unless status == "finished" |
| Player sends unknown message type | Send `error` back, do not crash |
| Redis connection failure | Wrap all Redis calls in try/except, send error to client |

---

## Final Checklist

Before considering the build complete, verify every item:

- [ ] `requirements.txt` has all 4 packages, nothing extra
- [ ] `models.py` imports cleanly, verification script passes
- [ ] `game.py` all 5 functions pass verification tests
- [ ] `redis_manager.py` all functions pass verification tests; every key has TTL set
- [ ] `main.py` starts with `uvicorn main:app --reload` without errors
- [ ] Two browser tabs can play a full game from lobby to game over
- [ ] Disconnecting one tab does not crash the server
- [ ] Redis keys disappear after TTL expires
- [ ] Play button correctly enables/disables based on whose turn it is
- [ ] Suit match correctly awards pile to winner
- [ ] Event log updates in real time on both clients

---

## How to Run

```bash
# Terminal 1
redis-server

# Terminal 2
cd luckystack
uvicorn main:app --reload --port 8000

# Browser
open http://localhost:8000
```