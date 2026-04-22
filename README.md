# LuckyStack

LuckyStack is a real-time multiplayer card game (Bhikar LuckyStack) built with FastAPI, Redis, and WebSockets.

The server is stateless: all game state is persisted in Redis, and all multiplayer events are broadcast through Redis Pub/Sub.

## Tech Stack

- Python 3.11+
- FastAPI
- Uvicorn
- Redis (async client)
- Single-file frontend (`static/index.html`) with embedded CSS and JavaScript

## Project Structure

```text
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

## Clone and Run

1. Clone the repository:

```bash
git clone <your-repo-url>
cd luckystack
```

2. Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

3. Install dependencies:

```bash
pip install -r requirements.txt
```

4. Start Redis in a separate terminal:

```bash
redis-server
```

5. Start the app:

```bash
uvicorn main:app --reload --port 8000
```

6. Open in browser:

```text
http://localhost:8000
```

## Game Flow

1. Player creates a room or joins with room code.
2. Each player opens a WebSocket connection.
3. Players click Ready.
4. Once all players are ready (minimum 2), game starts and cards are dealt.
5. Players play top cards in turn.
6. If top two pile cards share suit, current player wins pile and plays again.
7. Players with no cards are eliminated.
8. Last active player wins.
9. Players can vote rematch after game over.

## API Endpoints

- `POST /create-room`
  - Body: `{ "player_name": "optional" }`
  - Response: `{ "room_code": "XK92", "player_id": "uuid" }`

- `POST /join-room/{code}`
  - Body: `{ "player_name": "optional" }`
  - Response: `{ "player_id": "uuid" }`

- `GET /room/{code}/state`
  - Response:
    ```json
    {
      "status": "waiting",
      "player_count": 2,
      "pile_size": 0,
      "current_turn": null
    }
    ```

- `WS /ws/{room_code}/{player_id}`
  - Client events: `ready`, `play_card`, `rematch`
  - Server events: `waiting`, `game_start`, `card_played`, `pile_won`, `eliminated`, `game_over`, `error`, `player_disconnected`, `rematch_starting`

## Verification Checklist

Use this quick verification after startup:

1. Create room from browser tab 1.
2. Join room from browser tab 2 with same room code.
3. Click Ready in both tabs.
4. Confirm both tabs switch to game screen.
5. Play cards and confirm turn enforcement.
6. Verify suit-match pile win behavior.
7. Close one tab and confirm disconnect notice in remaining tab.

## Redis Notes

- Keys are namespaced as `luckystack:room:{code}:...`
- Every key creation/update path sets a TTL of 3600 seconds.
- Pub/Sub channel is `luckystack:channel:{code}`.

## Development Notes

- `game.py` is pure logic (no I/O) and easy to test in isolation.
- `redis_manager.py` contains all Redis interaction.
- `main.py` coordinates game state transitions and WebSocket workflows.
- `static/index.html` contains the complete frontend UI and game client logic.
