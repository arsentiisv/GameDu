from dotenv import load_dotenv
import os
import random
import psycopg2
from psycopg2.extras import RealDictCursor

load_dotenv()

class Database:
    def __init__(self):
        self.conn = None

    def connect(self):
        if self.conn and not self.conn.closed:
            return
        self.conn = psycopg2.connect(
            dbname=os.getenv("DB_NAME"),
            user=os.getenv("DB_USER"),
            password=os.getenv("DB_PASS"),
            host=os.getenv("DB_HOST"),
            port=os.getenv("DB_PORT"),
            cursor_factory=RealDictCursor
        )
        self.conn.autocommit = True

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None

    def add_user(self, telegram_id: int, username: str, starting_balance: int = 0):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users (telegram_id, username, balance, created_at)
                VALUES (%s, %s, %s, now())
                ON CONFLICT (telegram_id) DO UPDATE SET username = EXCLUDED.username
                RETURNING id, telegram_id, username, balance, created_at;
                """,
                (telegram_id, username, starting_balance)
            )
            return cur.fetchone()

    def get_user(self, telegram_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT id, telegram_id, username, balance, created_at FROM users WHERE telegram_id = %s;",
                (telegram_id,)
            )
            return cur.fetchone()

    def get_user_by_internal(self, user_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT id, telegram_id, username, balance, created_at FROM users WHERE id = %s;",
                (user_id,)
            )
            return cur.fetchone()

    def create_game(self, owner_telegram_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE telegram_id = %s;", (owner_telegram_id,))
            r = cur.fetchone()
            if not r:
                raise ValueError("user_not_found")
            owner_internal = r["id"]

            cur.execute("INSERT INTO games (status, created_at) VALUES (%s, now()) RETURNING id;", ("waiting",))
            game_id = cur.fetchone()["id"]

            cur.execute(
                "INSERT INTO game_players (game_id, user_id, is_host, joined_at) VALUES (%s, %s, TRUE, now());",
                (game_id, owner_internal)
            )
            return game_id

    def join_game(self, game_id: int, telegram_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE telegram_id = %s;", (telegram_id,))
            r = cur.fetchone()
            if not r:
                raise ValueError("user_not_found")
            user_internal = r["id"]

            cur.execute("SELECT id, status FROM games WHERE id = %s;", (game_id,))
            g = cur.fetchone()
            if not g:
                raise ValueError("game_not_found")
            if g["status"] != "waiting":
                raise ValueError("game_not_available")

            cur.execute("SELECT id FROM game_players WHERE game_id = %s AND user_id = %s;", (game_id, user_internal))
            if cur.fetchone():
                return

            cur.execute(
                "INSERT INTO game_players (game_id, user_id, is_host, joined_at) VALUES (%s, %s, FALSE, now());",
                (game_id, user_internal)
            )

    def get_players_in_game(self, game_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.id as user_internal_id, u.telegram_id, u.username, u.balance, gp.is_host
                FROM game_players gp
                JOIN users u ON gp.user_id = u.id
                WHERE gp.game_id = %s
                ORDER BY gp.joined_at;
                """,
                (game_id,)
            )
            return cur.fetchall()

    def start_game(self, game_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT status FROM games WHERE id = %s;", (game_id,))
            g = cur.fetchone()
            if not g:
                raise ValueError("game_not_found")
            if g["status"] != "waiting":
                raise ValueError("game_already_started")

            cur.execute("SELECT COUNT(*) as count FROM game_players WHERE game_id = %s;", (game_id,))
            if cur.fetchone()["count"] < 2:
                raise ValueError("not_enough_players")

            cur.execute("UPDATE games SET status='started' WHERE id = %s;", (game_id,))

            deck = [f"{r}{s}" for r in "6789TJQKA" for s in "CDHS"]
            random.shuffle(deck)

            cur.execute("SELECT user_id FROM game_players WHERE game_id = %s ORDER BY joined_at;", (game_id,))
            players = [row["user_id"] for row in cur.fetchall()]

            for uid in players:
                for _ in range(6):
                    if not deck:
                        break
                    card = deck.pop(0)
                    cur.execute(
                        "INSERT INTO game_player_cards (game_id, user_id, card, in_hand) VALUES (%s, %s, %s, TRUE);",
                        (game_id, uid, card)
                    )

            trump = deck[-1] if deck else "AH"
            cur.execute("UPDATE games SET trump_card = %s WHERE id = %s;", (trump, game_id))

            for pos, card in enumerate(deck):
                cur.execute(
                    "INSERT INTO game_deck_cards (game_id, card, position) VALUES (%s, %s, %s);",
                    (game_id, card, pos)
                )

            self.init_turn_order(game_id, players)

    def get_hand(self, game_id: int, telegram_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE telegram_id = %s;", (telegram_id,))
            u = cur.fetchone()
            if not u:
                raise ValueError("user_not_found")
            uid = u["id"]

            cur.execute(
                "SELECT card FROM game_player_cards WHERE game_id = %s AND user_id = %s AND in_hand = TRUE ORDER BY card;",
                (game_id, uid)
            )
            return [r["card"] for r in cur.fetchall()]

    def play_card(self, game_id: int, telegram_id: int, card: str, move_type: str):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE telegram_id = %s;", (telegram_id,))
            u = cur.fetchone()
            if not u:
                raise ValueError("user_not_found")
            uid = u["id"]

            role = self.get_player_role(game_id, uid)
            if (move_type == 'attack' and role != 'attacker') or (move_type == 'defense' and role != 'defender'):
                raise ValueError("invalid_move_for_role")

            cur.execute(
                "SELECT id FROM game_player_cards WHERE game_id=%s AND user_id=%s AND card=%s AND in_hand=TRUE;",
                (game_id, uid, card)
            )
            row = cur.fetchone()
            if not row:
                raise ValueError("card_not_in_hand")

            if move_type == 'attack':
                table = self.get_table_cards(game_id)
                if len(table) >= 6:
                    raise ValueError("max_attacks_reached")
                if not self.is_valid_attack(game_id, card):
                    raise ValueError("invalid_attack")
                cur.execute(
                    "INSERT INTO table_cards (game_id, attack_card, pair_order) VALUES (%s, %s, (SELECT COALESCE(MAX(pair_order)+1, 1) FROM table_cards WHERE game_id=%s));",
                    (game_id, card, game_id)
                )
            elif move_type == 'defense':
                attack_card = self.get_current_attack(game_id)
                if not attack_card:
                    raise ValueError("no_attack_to_defend")
                if not self.is_valid_defense(game_id, attack_card, card):
                    raise ValueError("invalid_defense")
                cur.execute(
                    "UPDATE table_cards SET defense_card = %s WHERE game_id = %s AND attack_card = %s AND defense_card IS NULL;",
                    (card, game_id, attack_card)
                )

            cur.execute("UPDATE game_player_cards SET in_hand=FALSE WHERE id=%s;", (row["id"],))
            cur.execute(
                "INSERT INTO moves (game_id, user_id, card, move_type, move_time) VALUES (%s, %s, %s, %s, now());",
                (game_id, uid, card, move_type)
            )

    def init_turn_order(self, game_id: int, user_ids: list):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("DELETE FROM game_turns WHERE game_id = %s;", (game_id,))
            for idx, uid in enumerate(user_ids):
                role = 'attacker' if idx == 0 else 'defender' if idx == 1 else 'waiting'
                cur.execute(
                    "INSERT INTO game_turns (game_id, user_id, turn_order, is_current, role) VALUES (%s, %s, %s, %s, %s);",
                    (game_id, uid, idx, idx == 0, role)
                )

    def get_current_player(self, game_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM game_turns WHERE game_id = %s AND is_current = TRUE LIMIT 1;", (game_id,))
            r = cur.fetchone()
            return r["user_id"] if r else None

    def get_player_role(self, game_id: int, user_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT role FROM game_turns WHERE game_id = %s AND user_id = %s;", (game_id, user_id))
            r = cur.fetchone()
            return r["role"] if r else None

    def next_turn(self, game_id: int, took_cards: bool = False):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT id, user_id, role, is_current FROM game_turns WHERE game_id = %s ORDER BY turn_order;",
                        (game_id,))
            rows = cur.fetchall()
            if not rows:
                return None

            current_idx = next((i for i, r in enumerate(rows) if r['is_current'] is True), None)
            if current_idx is None:
                return None

            cur.execute("UPDATE game_turns SET is_current = FALSE WHERE id = %s;", (rows[current_idx]['id'],))

            current_role = rows[current_idx]['role']
            if current_role == 'defender':
                defender_idx = current_idx
                if not took_cards:
                    if len(rows) == 2:
                        next_attacker_idx = defender_idx
                        next_defender_idx = 0
                    else:
                        next_attacker_idx = defender_idx
                        next_defender_idx = (next_attacker_idx + 1) % len(rows)
                    cur.execute("DELETE FROM table_cards WHERE game_id = %s;", (game_id,))
                else:
                    attacker_idx = next(i for i, r in enumerate(rows) if r['role'] == 'attacker')
                    next_attacker_idx = attacker_idx
                    next_defender_idx = (defender_idx + 1) % len(rows)
                    if next_defender_idx == next_attacker_idx:
                        next_defender_idx = (next_defender_idx + 1) % len(rows)
                for i, row in enumerate(rows):
                    new_role = 'attacker' if i == next_attacker_idx else 'defender' if i == next_defender_idx else 'waiting'
                    is_curr = (i == next_attacker_idx)
                    cur.execute("UPDATE game_turns SET role = %s, is_current = %s WHERE id = %s;",
                                (new_role, is_curr, row['id']))

                return rows[next_attacker_idx]['user_id']
            else:
                defender_row = next((r for r in rows if r['role'] == 'defender'), None)
                if defender_row:
                    cur.execute("UPDATE game_turns SET is_current = TRUE WHERE id = %s;", (defender_row['id'],))
                    return defender_row['user_id']
                return None

    def draw_card(self, game_id: int, user_id: int, count: int = 1):
        self.connect()
        with self.conn.cursor() as cur:
            for _ in range(count):
                cur.execute("SELECT card FROM game_deck_cards WHERE game_id = %s ORDER BY position LIMIT 1;", (game_id,))
                r = cur.fetchone()
                if not r:
                    return
                card = r["card"]
                cur.execute("DELETE FROM game_deck_cards WHERE game_id = %s AND card = %s;", (game_id, card))
                cur.execute(
                    "INSERT INTO game_player_cards (game_id, user_id, card, in_hand) VALUES (%s, %s, %s, TRUE);",
                    (game_id, user_id, card)
                )

    def get_table_cards(self, game_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT attack_card, defense_card FROM table_cards WHERE game_id = %s ORDER BY pair_order;", (game_id,))
            return cur.fetchall()

    def get_current_attack(self, game_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT attack_card FROM table_cards WHERE game_id = %s AND defense_card IS NULL ORDER BY pair_order LIMIT 1;", (game_id,))
            r = cur.fetchone()
            return r["attack_card"] if r else None

    def is_valid_attack(self, game_id: int, card: str):
        table = self.get_table_cards(game_id)
        if not table:
            return True
        ranks = {t["attack_card"][:-1] for t in table} | {t["defense_card"][:-1] for t in table if t["defense_card"]}
        return card[:-1] in ranks

    def is_valid_defense(self, game_id: int, attack_card: str, defense_card: str):
        cur = self.conn.cursor()
        cur.execute("SELECT trump_card FROM games WHERE id = %s;", (game_id,))
        trump = cur.fetchone()["trump_card"][-1]
        attack_suit = attack_card[-1]
        attack_rank = "6789TJQKA".index(attack_card[:-1])
        defense_suit = defense_card[-1]
        defense_rank = "6789TJQKA".index(defense_card[:-1])

        if defense_suit == attack_suit and defense_rank > attack_rank:
            return True
        if defense_suit == trump and attack_suit != trump:
            return True
        return False

    def take_cards(self, game_id: int, user_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT attack_card, defense_card FROM table_cards WHERE game_id = %s;", (game_id,))
            cards = cur.fetchall()
            for card in cards:
                if card["attack_card"]:
                    cur.execute(
                        "INSERT INTO game_player_cards (game_id, user_id, card, in_hand) VALUES (%s, %s, %s, TRUE);",
                        (game_id, user_id, card["attack_card"])
                    )
                if card["defense_card"]:
                    cur.execute(
                        "INSERT INTO game_player_cards (game_id, user_id, card, in_hand) VALUES (%s, %s, %s, TRUE);",
                        (game_id, user_id, card["defense_card"])
                    )
            cur.execute("DELETE FROM table_cards WHERE game_id = %s;", (game_id,))
            cur.execute(
                "INSERT INTO moves (game_id, user_id, card, move_type, move_time) VALUES (%s, %s, %s, %s, now());",
                (game_id, user_id, 'none', 'take')
            )

    def get_active_game(self, telegram_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE telegram_id = %s;", (telegram_id,))
            u = cur.fetchone()
            if not u:
                return None
            internal = u["id"]
            cur.execute("SELECT game_id FROM game_players WHERE user_id = %s ORDER BY joined_at DESC LIMIT 1;", (internal,))
            r = cur.fetchone()
            return r["game_id"] if r else None

    def get_trump(self, game_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT trump_card FROM games WHERE id = %s;", (game_id,))
            r = cur.fetchone()
            return r["trump_card"] if r else None

    def check_game_end(self, game_id: int):
        self.connect()
        with self.conn.cursor() as cur:
            cur.execute("SELECT user_id FROM game_player_cards WHERE game_id = %s AND in_hand = TRUE GROUP BY user_id HAVING COUNT(*) = 0;", (game_id,))
            winners = [r["user_id"] for r in cur.fetchall()]
            players = self.get_players_in_game(game_id)
            if len(winners) == len(players) - 1:
                cur.execute("SELECT user_id FROM game_player_cards WHERE game_id = %s AND in_hand = TRUE GROUP BY user_id;", (game_id,))
                fool = cur.fetchone()
                if fool:
                    cur.execute("UPDATE games SET status = 'finished' WHERE id = %s;", (game_id,))
                    return fool["user_id"]
            return None
