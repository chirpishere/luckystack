import random

RANK_VALUES = {
    "A": 14,
    "K": 13,
    "Q": 12,
    "J": 11,
    "10": 10,
    "9": 9,
    "8": 8,
    "7": 7,
    "6": 6,
    "5": 5,
    "4": 4,
    "3": 3,
    "2": 2,
}

RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
SUITS = ["♠", "♥", "♦", "♣"]


def generate_deck() -> list[str]:
    deck = [f"{rank}{suit}" for suit in SUITS for rank in RANKS]
    random.shuffle(deck)
    return deck


def deal_cards(deck: list[str], num_players: int) -> dict[int, list[str]]:
    hands = {player_idx: [] for player_idx in range(num_players)}
    for index, card in enumerate(deck):
        hands[index % num_players].append(card)
    return hands


def get_suit(card: str) -> str:
    return card[-1]


def is_suit_match(card1: str, card2: str) -> bool:
    return get_suit(card1) == get_suit(card2)


def get_next_turn(player_ids: list[str], current_id: str, eliminated: set[str]) -> str:
    active_players = [pid for pid in player_ids if pid not in eliminated]
    if len(active_players) == 1:
        return active_players[0]

    current_index = player_ids.index(current_id)
    total = len(player_ids)

    for offset in range(1, total + 1):
        next_player = player_ids[(current_index + offset) % total]
        if next_player not in eliminated:
            return next_player

    return current_id
