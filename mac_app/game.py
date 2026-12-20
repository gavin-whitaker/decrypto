"""Decrypto LAN multiplayer game engine with Wavelength-style consensus voting."""

from __future__ import annotations

import random
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_TEAM_NAMES = ["Cyan Team", "Coral Team"]
VALID_DIGITS = ("1", "2", "3", "4")
MAX_ROUNDS = 8
AUTO_ADVANCE_SECONDS = 5
MAX_CLUE_LENGTH = 40
RECOMMENDED_MAX_TEAM_SIZE = 4
MIN_TEAM_PLAYERS = 2
CLUE_MODES = ("simultaneous", "sequential")


class GameError(ValueError):
    """User-facing validation error safe to return to clients."""


def load_wordlist(wordlist_path: Path | None = None) -> list[str]:
    """Load non-empty words from the repository wordlist.txt."""
    if wordlist_path is None:
        wordlist_path = Path(__file__).resolve().parent.parent / "wordlist.txt"
    words = [line.strip() for line in wordlist_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(words) < 16:
        raise ValueError(f"Expected at least 16 words in {wordlist_path}, found {len(words)}")
    return words


def _norm_word(value: str) -> str:
    return " ".join(value.strip().lower().split())


def _within_one_edit(a: str, b: str) -> bool:
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(a) == len(b):
            i += 1
        j += 1
    return edits + (len(b) - j) <= 1


def _tiebreak_word_matches(guess: str, target: str) -> bool:
    """Forgiving keyword match so tiebreakers can be scored without a judge:
    ignores case, spacing, punctuation, a plural "s", and one typo in longer words."""
    g = "".join(ch for ch in _norm_word(guess) if ch.isalnum())
    t = "".join(ch for ch in _norm_word(target) if ch.isalnum())
    if not g or not t:
        return False
    if g == t or g.rstrip("s") == t.rstrip("s"):
        return True
    return min(len(g), len(t)) >= 5 and _within_one_edit(g, t)


@dataclass
class Player:
    id: str
    name: str
    public_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    team_id: int | None = None
    connected: bool = True


@dataclass
class VoteSession:
    guessing_team_id: int
    target_team_id: int
    draft: list[str | None] = field(default_factory=lambda: [None, None, None])
    agreed_by: set[str] = field(default_factory=set)
    locked: bool = False
    no_attempt: bool = False

    def is_valid_draft(self) -> bool:
        return (
            len(self.draft) == 3
            and all(d in VALID_DIGITS for d in self.draft)
            and len(set(self.draft)) == 3
        )


@dataclass
class Team:
    id: int
    name: str
    words: list[str] = field(default_factory=list)
    interceptions: int = 0
    miscommunications: int = 0
    notes: str = ""
    encryptor_id: str | None = None
    current_code: list[str] = field(default_factory=list)
    current_hints: list[str] | None = None
    turn_revealed: bool = False
    history: list[dict[str, Any]] = field(default_factory=list)
    chat_messages: list[dict[str, Any]] = field(default_factory=list)


class DecryptoGame:
    """Authoritative in-memory state machine for a hosted Decrypto match."""

    def __init__(self, wordlist: list[str] | None = None, rng: random.Random | None = None) -> None:
        self.wordlist = wordlist if wordlist is not None else load_wordlist()
        self.rng = rng or random.Random()
        self.phase: str = "lobby"  # lobby | giving_hints | voting | turn_reveal | tiebreaker | game_over
        self.round_num: int = 0
        self.active_team_idx: int = 0
        self.num_teams: int = 2
        self.team_names: list[str] = list(DEFAULT_TEAM_NAMES)
        self.vote_seconds: int | None = 60
        self.win_interceptions: int = 2
        self.lose_miscommunications: int = 2
        self.clue_mode: str = "simultaneous"  # Official rules default: both teams write before reveal
        self.vote_deadline: float | None = None
        self.paused_remaining: float | None = None
        self.paused_by_disconnect: bool = False
        self.auto_advance_at: float | None = None
        self.players: dict[str, Player] = {}
        self.teams: list[Team] = []
        self.vote_sessions: dict[tuple[int, int], VoteSession] = {}
        self.result: dict[str, Any] | None = None
        self.tiebreak: dict[str, Any] | None = None
        self._rebuild_lobby_teams()

    # ------------------------------------------------------------------
    # Lobby & Host Configuration
    # ------------------------------------------------------------------

    def _rebuild_lobby_teams(self) -> None:
        self.num_teams = 2
        while len(self.team_names) < 2:
            idx = len(self.team_names)
            self.team_names.append(DEFAULT_TEAM_NAMES[idx] if idx < len(DEFAULT_TEAM_NAMES) else f"Team {idx + 1}")
        self.team_names = self.team_names[:2]
        self.teams = [Team(id=i, name=self.team_names[i]) for i in range(2)]
        for p in self.players.values():
            if p.team_id is not None and p.team_id >= 2:
                p.team_id = None

    def _resolve_player(self, identifier: str) -> Player | None:
        """Look up a player by internal id or public_id."""
        if identifier in self.players:
            return self.players[identifier]
        for p in self.players.values():
            if p.public_id == identifier:
                return p
        return None

    def verify_player_token(self, player_id: str, token: str | None) -> bool:
        """Constant-time verification of a player's reconnect token."""
        player = self.players.get(player_id)
        if not player or not isinstance(token, str) or not token:
            return False
        return secrets.compare_digest(player.token, token)

    def _name_in_use(self, name: str, exclude_player_id: str | None = None) -> bool:
        key = name.strip().casefold()
        for p in self.players.values():
            if exclude_player_id is not None and p.id == exclude_player_id:
                continue
            if p.name.strip().casefold() == key:
                return True
        return False

    def join_player(
        self,
        name: str,
        player_id: str | None = None,
        token: str | None = None,
    ) -> Player:
        clean_name = name.strip()[:24]
        if not clean_name:
            raise GameError("Player name cannot be empty.")

        # Reconnect only if BOTH player_id exists AND token matches
        if player_id and player_id in self.players:
            if self.verify_player_token(player_id, token):
                player = self.players[player_id]
                if self._name_in_use(clean_name, exclude_player_id=player.id):
                    raise GameError("That name is already taken. Pick another name.")
                player.name = clean_name
                self.set_connected(player.id, True)
                return player
        # A player who lost their saved credentials (other browser, cleared storage)
        # may reclaim their own seat by name, but only while that seat is offline.
        # The token is rotated so the old device can no longer connect.
        key = clean_name.casefold()
        same_name = next((p for p in self.players.values() if p.name.strip().casefold() == key), None)
        if same_name is not None:
            if same_name.connected:
                raise GameError("That name is in use by a connected player. If that's you, wait a few seconds and try again.")
            same_name.token = secrets.token_urlsafe(32)
            self.set_connected(same_name.id, True)
            return same_name

        if self.phase != "lobby":
            raise GameError("Game already in progress. Rejoin with the exact name you used before.")

        pid = str(uuid.uuid4())
        player = Player(
            id=pid,
            name=clean_name,
            public_id=uuid.uuid4().hex[:10],
            token=secrets.token_urlsafe(32),
            team_id=None,
            connected=True,
        )
        self.players[pid] = player
        return player

    def set_connected(self, player_id: str, connected: bool) -> None:
        player = self.players.get(player_id)
        if not player:
            return
        was_connected = player.connected
        player.connected = connected
        if was_connected != connected and self.phase == "voting":
            self._reconcile_voting_after_membership_change(player_id if not connected else None)

    def configure_lobby(
        self,
        num_teams: int | None = None,
        team_names: list[str] | None = None,
        vote_seconds: int | None | str = "UNCHANGED",
        win_interceptions: int | None = None,
        lose_miscommunications: int | None = None,
        clue_mode: str | None = None,
    ) -> None:
        if self.phase != "lobby":
            raise GameError("Cannot reconfigure teams after the game has started.")
        if num_teams is not None:
            if int(num_teams) != 2:
                raise GameError("Decrypto is played with 2 teams.")
            self.num_teams = 2
        if team_names is not None:
            if not isinstance(team_names, list):
                raise GameError("Team names must be a list.")
            cleaned = [str(n).strip()[:24] or f"Team {i + 1}" for i, n in enumerate(team_names[:2])]
            while len(cleaned) < 2:
                idx = len(cleaned)
                cleaned.append(DEFAULT_TEAM_NAMES[idx])
            self.team_names = cleaned
        if vote_seconds != "UNCHANGED":
            if vote_seconds is None or vote_seconds == 0:
                self.vote_seconds = None
            else:
                try:
                    sec = int(vote_seconds)
                except (ValueError, TypeError) as exc:
                    raise GameError("Invalid vote timer value.") from exc
                if sec < 10 or sec > 600:
                    raise GameError("Vote timer must be between 10 and 600 seconds (or off).")
                self.vote_seconds = sec
        if win_interceptions is not None:
            try:
                val = int(win_interceptions)
            except (ValueError, TypeError) as exc:
                raise GameError("Invalid interceptions target.") from exc
            if not 1 <= val <= 10:
                raise GameError("Interceptions to win must be between 1 and 10.")
            self.win_interceptions = val
        if lose_miscommunications is not None:
            try:
                val = int(lose_miscommunications)
            except (ValueError, TypeError) as exc:
                raise GameError("Invalid miscommunications limit.") from exc
            if not 1 <= val <= 10:
                raise GameError("Miscommunications to lose must be between 1 and 10.")
            self.lose_miscommunications = val
        if clue_mode is not None:
            mode = str(clue_mode).strip().lower()
            if mode not in CLUE_MODES:
                raise GameError("Clue mode must be simultaneous or sequential.")
            self.clue_mode = mode
        self._rebuild_lobby_teams()

    def assign_player_team(self, player_identifier: str, team_id: int | None) -> None:
        if self.phase != "lobby":
            raise GameError("Teams are locked once the game starts.")
        player = self._resolve_player(player_identifier)
        if not player:
            raise GameError("Unknown player.")
        if team_id is not None and not (0 <= team_id < self.num_teams):
            raise GameError("Invalid team.")
        player.team_id = team_id

    def randomize_teams(self) -> None:
        if self.phase != "lobby":
            raise GameError("Teams are locked once the game starts.")
        # Only assign connected players; leave disconnected unassigned
        pids = [p.id for p in self.players.values() if p.connected]
        for p in self.players.values():
            if not p.connected:
                p.team_id = None
        self.rng.shuffle(pids)
        for idx, pid in enumerate(pids):
            self.players[pid].team_id = idx % self.num_teams

    def kick_player(self, player_identifier: str) -> str:
        """Remove a player from the game. Returns their internal player_id."""
        player = self._resolve_player(player_identifier)
        if not player:
            raise GameError("Unknown player.")

        if self.phase in ("giving_hints", "voting") and player.connected:
            raise GameError("You can kick connected players in the lobby or between rounds, or kick disconnected players anytime.")

        pid = player.id
        team_id = player.team_id
        del self.players[pid]

        if team_id is not None and team_id < len(self.teams):
            team = self.teams[team_id]
            if team.encryptor_id == pid:
                remaining = [p for p in self.team_players(team_id) if p.connected] or self.team_players(team_id)
                team.encryptor_id = remaining[0].id if remaining else None

        if self.phase == "voting":
            self._reconcile_voting_after_membership_change(pid, kicked_team_id=team_id)

        return pid

    def team_players(self, team_id: int) -> list[Player]:
        return [p for p in self.players.values() if p.team_id == team_id]

    def connected_team_players(self, team_id: int) -> list[Player]:
        return [p for p in self.players.values() if p.team_id == team_id and p.connected]

    def _lobby_readiness(self) -> dict[str, Any]:
        errors: list[str] = []
        warnings: list[str] = []
        if len(self.teams) != 2:
            errors.append("Decrypto requires exactly 2 teams.")
        for t in self.teams:
            connected = self.connected_team_players(t.id)
            short = MIN_TEAM_PLAYERS - len(connected)
            if short > 0:
                plural = "player" if short == 1 else "players"
                errors.append(f"{t.name} needs {short} more {plural}.")
            elif len(connected) > RECOMMENDED_MAX_TEAM_SIZE:
                warnings.append(
                    f"{t.name} has {len(connected)} players (rulebook recommends 2–{RECOMMENDED_MAX_TEAM_SIZE})."
                )
        return {
            "can_start": len(errors) == 0,
            "start_errors": errors,
            "team_warnings": warnings,
            "disconnected_count": sum(1 for p in self.players.values() if not p.connected),
        }

    # ------------------------------------------------------------------
    # Game Lifecycle
    # ------------------------------------------------------------------

    def start_game(self) -> None:
        if self.phase != "lobby":
            raise GameError("Game is already running.")
        if len(self.teams) != 2:
            raise GameError("Decrypto is played with 2 teams.")

        # Drop disconnected players from teams before checking minimums
        for p in self.players.values():
            if not p.connected:
                p.team_id = None

        for t in self.teams:
            if len(self.connected_team_players(t.id)) < MIN_TEAM_PLAYERS:
                raise GameError("Each team needs at least 2 players to start.")

        needed_words = 4 * len(self.teams)
        if len(self.wordlist) < needed_words:
            raise GameError("Not enough words in wordlist.")
        dealt = self.rng.sample(self.wordlist, needed_words)
        for idx, team in enumerate(self.teams):
            team.words = dealt[idx * 4 : (idx + 1) * 4]
            team.interceptions = 0
            team.miscommunications = 0
            team.notes = ""
            team.history = []
            team.chat_messages = []

        self.result = None
        self.tiebreak = None
        self.paused_by_disconnect = False
        self.round_num = 0
        self._start_next_round()

    def reset_to_lobby(self) -> None:
        self.phase = "lobby"
        self.auto_advance_at = None
        self.round_num = 0
        self.active_team_idx = 0
        self.vote_deadline = None
        self.paused_remaining = None
        self.paused_by_disconnect = False
        self.vote_sessions.clear()
        self.result = None
        self.tiebreak = None
        # Drop disconnected players from teams for rematch readiness
        for p in self.players.values():
            if not p.connected:
                p.team_id = None
        self._rebuild_lobby_teams()

    def _start_next_round(self) -> None:
        self.round_num += 1
        self.active_team_idx = 0
        self.phase = "giving_hints"
        self.vote_deadline = None
        self.paused_remaining = None
        self.paused_by_disconnect = False
        self.vote_sessions.clear()
        self.result = None
        self.tiebreak = None

        for team in self.teams:
            members = self.connected_team_players(team.id) or self.team_players(team.id)
            team.encryptor_id = members[(self.round_num - 1) % len(members)].id if members else None
            team.current_code = self.rng.sample(list(VALID_DIGITS), 3)
            team.current_hints = None
            team.turn_revealed = False

    def set_encryptor(self, player_identifier: str) -> None:
        """Host-only: make this player their team's code giver for the current round."""
        if self.phase != "giving_hints":
            raise GameError("The code giver can only be changed while clues are being written.")
        player = self._resolve_player(player_identifier)
        if not player or player.team_id is None:
            raise GameError("Player is not on a team.")
        team = self.teams[player.team_id]
        if team.current_hints is not None:
            raise GameError("That team has already submitted clues this round.")
        team.encryptor_id = player.id

    def _used_clues_for_team(self, team: Team) -> set[str]:
        used: set[str] = set()
        for entry in team.history:
            for hint in entry.get("hints", []):
                if hint and hint != "(skipped)":
                    used.add(_norm_word(hint))
        return used

    def submit_hints(self, player_id: str, hints: list[str]) -> None:
        if self.phase != "giving_hints":
            raise GameError("Not in clue-giving phase.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise GameError("Player is not on a team.")
        team = self.teams[player.team_id]
        if self.clue_mode == "sequential" and team.id != self.active_team_idx:
            raise GameError("It is not your team's turn to give clues.")
        if team.encryptor_id != player_id:
            raise GameError("Only this round's Encryptor can submit clues.")
        if team.current_hints is not None:
            raise GameError("Clues already submitted for this round.")
        if not isinstance(hints, list) or len(hints) != 3:
            raise GameError("Please enter all 3 clues.")

        cleaned: list[str] = []
        for raw in hints:
            if not isinstance(raw, str):
                raise GameError("Please enter all 3 clues.")
            trimmed = raw.strip()
            if not trimmed:
                raise GameError("Please enter all 3 clues.")
            if len(trimmed) > MAX_CLUE_LENGTH:
                raise GameError(f"Clues must be {MAX_CLUE_LENGTH} characters or fewer.")
            cleaned.append(trimmed)

        norms = [_norm_word(c) for c in cleaned]
        if len(set(norms)) != 3:
            raise GameError("Each of your 3 clues must be different.")

        used = self._used_clues_for_team(team)
        for clue, norm in zip(cleaned, norms):
            if norm in used:
                raise GameError(f'Clue "{clue}" was already used by your team in an earlier round.')

        team.current_hints = cleaned

        if self.clue_mode == "sequential":
            self._enter_voting_for_team(self.active_team_idx)
        elif all(t.current_hints is not None for t in self.teams):
            self._enter_voting_for_team(0)

    def encryptor_locked(self, player_id: str) -> bool:
        """Lock Encryptor chat/notes only while writing clues or while own team is decoding them."""
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            return False
        team = self.teams[player.team_id]
        if team.encryptor_id != player_id:
            return False
        if self.phase == "giving_hints":
            if self.clue_mode == "simultaneous":
                return True
            return self.active_team_idx == team.id
        if self.phase == "voting":
            return self.active_team_idx == team.id
        return False

    # ------------------------------------------------------------------
    # Wavelength-Style Consensus Voting (One Active Team at a Time)
    # ------------------------------------------------------------------

    def eligible_voters(
        self,
        guessing_team_id: int,
        target_team_id: int,
        connected_only: bool = True,
    ) -> list[str]:
        members = self.connected_team_players(guessing_team_id) if connected_only else self.team_players(guessing_team_id)
        if guessing_team_id == target_team_id:
            encryptor_id = self.teams[guessing_team_id].encryptor_id
            return [p.id for p in members if p.id != encryptor_id]
        return [p.id for p in members]

    def _stalled_sessions(self) -> list[dict[str, Any]]:
        if self.phase != "voting":
            return []
        stalled: list[dict[str, Any]] = []
        for (g_id, t_id), session in sorted(self.vote_sessions.items()):
            if session.locked:
                continue
            connected = self.eligible_voters(g_id, t_id, connected_only=True)
            if not connected:
                all_eligible = self.eligible_voters(g_id, t_id, connected_only=False)
                missing_names = [self.players[pid].name for pid in all_eligible if pid in self.players]
                stalled.append(
                    {
                        "team_id": g_id,
                        "team_name": self.teams[g_id].name,
                        "target_team_id": t_id,
                        "missing_players": missing_names,
                    }
                )
        return stalled

    def _pause_for_disconnect(self) -> None:
        if self.phase != "voting":
            return
        if self.vote_deadline is not None and self.paused_remaining is None:
            self.paused_remaining = max(0.0, self.vote_deadline - time.time())
            self.vote_deadline = None
        self.paused_by_disconnect = True

    def _resume_from_disconnect_if_ready(self) -> None:
        if self.phase != "voting" or not self.paused_by_disconnect:
            return
        if self._stalled_sessions():
            return
        self.paused_by_disconnect = False
        if self.paused_remaining is not None:
            self.vote_deadline = time.time() + self.paused_remaining
            self.paused_remaining = None

    def _reconcile_voting_after_membership_change(
        self,
        removed_player_id: str | None = None,
        kicked_team_id: int | None = None,
    ) -> None:
        if self.phase != "voting":
            return
        for (g_id, t_id), session in self.vote_sessions.items():
            if session.locked:
                continue
            if removed_player_id:
                session.agreed_by.discard(removed_player_id)
            connected_voters = self.eligible_voters(g_id, t_id, connected_only=True)
            all_voters = self.eligible_voters(g_id, t_id, connected_only=False)
            if not all_voters and kicked_team_id == g_id:
                # Last eligible voter was kicked: resolve as no-attempt (never auto-correct, never miscommunication)
                session.no_attempt = True
                session.locked = True
            elif connected_voters and session.is_valid_draft() and set(connected_voters).issubset(session.agreed_by):
                session.locked = True

        if all(s.locked for s in self.vote_sessions.values()):
            self.paused_by_disconnect = False
            self._resolve_active_turn()
            return

        if self._stalled_sessions():
            self._pause_for_disconnect()
        else:
            self._resume_from_disconnect_if_ready()

    def _enter_voting_for_team(self, team_idx: int) -> None:
        self.active_team_idx = team_idx
        self.phase = "voting"
        self.vote_sessions.clear()
        self.paused_remaining = None
        self.paused_by_disconnect = False
        self.vote_deadline = (time.time() + self.vote_seconds) if self.vote_seconds else None

        target = self.teams[team_idx]
        if target.current_hints is None:
            target.current_hints = ["(skipped)", "(skipped)", "(skipped)"]

        for g_team in self.teams:
            session = VoteSession(guessing_team_id=g_team.id, target_team_id=target.id)
            # NEVER auto-fill or auto-lock as correct if no connected eligible voters exist.
            self.vote_sessions[(g_team.id, target.id)] = session

        if self._stalled_sessions():
            self._pause_for_disconnect()

    def update_vote_draft(self, player_id: str, target_team_id: int, slot: int, digit: str | None) -> None:
        if self.phase != "voting":
            raise GameError("Not in voting phase.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise GameError("Player is not on a team.")
        key = (player.team_id, target_team_id)
        session = self.vote_sessions.get(key)
        if not session:
            raise GameError("No active vote for that team.")
        if player_id not in self.eligible_voters(player.team_id, target_team_id, connected_only=False):
            raise GameError("Encryptor cannot vote on their own team's code.")
        if session.locked:
            raise GameError("This vote is already locked in.")
        if slot not in (0, 1, 2):
            raise GameError("Invalid code slot.")
        if digit is not None and digit not in VALID_DIGITS:
            raise GameError("Digit must be 1, 2, 3, or 4.")

        if session.draft[slot] == digit:
            return
        if digit is not None:
            for other in (0, 1, 2):
                if other != slot and session.draft[other] == digit:
                    session.draft[other] = None
        session.draft[slot] = digit
        session.agreed_by.clear()

    def toggle_vote_agree(self, player_id: str, target_team_id: int) -> None:
        if self.phase != "voting":
            raise GameError("Not in voting phase.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise GameError("Player is not on a team.")
        key = (player.team_id, target_team_id)
        session = self.vote_sessions.get(key)
        if not session:
            raise GameError("No active vote for that team.")
        voters = self.eligible_voters(player.team_id, target_team_id, connected_only=True)
        if player_id not in self.eligible_voters(player.team_id, target_team_id, connected_only=False):
            raise GameError("Encryptor cannot vote on their own team's code.")
        if session.locked:
            return
        if not session.is_valid_draft():
            raise GameError("Pick 3 unique digits (1-4) before locking in.")

        if player_id in session.agreed_by:
            session.agreed_by.remove(player_id)
        else:
            session.agreed_by.add(player_id)

        if voters and set(voters).issubset(session.agreed_by):
            session.locked = True

        if all(s.locked for s in self.vote_sessions.values()):
            self.paused_by_disconnect = False
            self._resolve_active_turn()

    def check_timer_expired(self, now: float | None = None) -> bool:
        if self.phase != "voting" or self.vote_deadline is None or self.paused_remaining is not None:
            return False
        current = time.time() if now is None else now
        if current >= self.vote_deadline:
            self.force_reveal_round()
            return True
        return False

    def toggle_pause_timer(self) -> None:
        if self.phase != "voting" or self.vote_seconds is None:
            return
        if self._stalled_sessions():
            # Keep paused while a team has zero connected voters
            return
        now = time.time()
        if self.paused_remaining is None:
            if self.vote_deadline is not None:
                self.paused_remaining = max(0.0, self.vote_deadline - now)
                self.vote_deadline = None
        else:
            self.vote_deadline = now + self.paused_remaining
            self.paused_remaining = None
            self.paused_by_disconnect = False

    def force_reveal_round(self) -> None:
        if self.phase == "giving_hints":
            if self.clue_mode == "sequential":
                team = self.teams[self.active_team_idx]
                if team.current_hints is None:
                    team.current_hints = ["(skipped)", "(skipped)", "(skipped)"]
                self._enter_voting_for_team(self.active_team_idx)
            else:
                for team in self.teams:
                    if team.current_hints is None:
                        team.current_hints = ["(skipped)", "(skipped)", "(skipped)"]
                self._enter_voting_for_team(0)
            return
        if self.phase == "voting":
            for (g_id, t_id), session in self.vote_sessions.items():
                if not session.locked:
                    connected_voters = self.eligible_voters(g_id, t_id, connected_only=True)
                    if not connected_voters and not session.is_valid_draft():
                        session.no_attempt = True
                    session.locked = True
            self.paused_by_disconnect = False
            self._resolve_active_turn()
            return
        if self.phase == "tiebreaker" and self.tiebreak:
            self.tiebreak["revealed"] = True
            self.auto_advance_at = time.time() + AUTO_ADVANCE_SECONDS

    def _resolve_active_turn(self) -> None:
        self.phase = "turn_reveal"
        self.auto_advance_at = time.time() + AUTO_ADVANCE_SECONDS
        self.vote_deadline = None
        self.paused_remaining = None
        self.paused_by_disconnect = False

        target = self.teams[self.active_team_idx]
        target.turn_revealed = True
        guesses_out: list[dict[str, Any]] = []

        for (g_id, t_id), session in self.vote_sessions.items():
            if t_id != target.id:
                continue
            guessing = self.teams[g_id]
            guess_digits = [d or "?" for d in session.draft]
            no_attempt = bool(session.no_attempt)
            correct = (not no_attempt) and session.is_valid_draft() and guess_digits == target.current_code
            # Interceptions only score from round 2 onwards; round 1 attempts are practice.
            practice = g_id != target.id and self.round_num == 1
            if not no_attempt:
                if g_id == target.id:
                    if not correct:
                        guessing.miscommunications += 1
                elif correct and not practice:
                    guessing.interceptions += 1
            guesses_out.append(
                {
                    "guessing_team_id": g_id,
                    "guessing_team_name": guessing.name,
                    "guess": "—" if no_attempt else "".join(guess_digits),
                    "guess_digits": ["?", "?", "?"] if no_attempt else guess_digits,
                    "correct": correct,
                    "no_attempt": no_attempt,
                    "practice": practice,
                    "is_own_team": g_id == target.id,
                }
            )

        guesses_out.sort(key=lambda g: (0 if g["is_own_team"] else 1, g["guessing_team_id"]))

        target.history.append(
            {
                "round": self.round_num,
                "code": "".join(target.current_code),
                "code_digits": list(target.current_code),
                "hints": list(target.current_hints or []),
                "encryptor_name": self.players[target.encryptor_id].name if target.encryptor_id in self.players else "",
                "guesses": guesses_out,
            }
        )

    def check_auto_advance(self, now: float | None = None) -> bool:
        """Move past a reveal (or a fully submitted tiebreaker) once its countdown ends."""
        if self.auto_advance_at is None:
            return False
        current = time.time() if now is None else now
        if current < self.auto_advance_at:
            return False
        self.auto_advance_at = None
        if self.phase == "turn_reveal":
            self.advance_next()
            return True
        if self.phase == "tiebreaker" and self._tiebreak_words_visible_to_host():
            self.finalize_tiebreak()
            return True
        return False

    def advance_next(self) -> None:
        if self.phase != "turn_reveal":
            raise GameError("Can only advance after the active team's code is revealed.")
        self.auto_advance_at = None
        if self.active_team_idx + 1 < len(self.teams):
            next_idx = self.active_team_idx + 1
            if self.clue_mode == "sequential":
                self.active_team_idx = next_idx
                self.phase = "giving_hints"
                self.vote_deadline = None
                self.paused_remaining = None
                self.paused_by_disconnect = False
                self.vote_sessions.clear()
            else:
                self._enter_voting_for_team(next_idx)
        else:
            self._end_of_round_check()

    def advance_next_round(self) -> None:
        self.advance_next()

    # ------------------------------------------------------------------
    # End of round / tiebreaker / game over
    # ------------------------------------------------------------------

    def _team_score(self, team: Team) -> int:
        return team.interceptions - team.miscommunications

    def _threshold_winners(self) -> list[Team]:
        return [t for t in self.teams if t.interceptions >= self.win_interceptions]

    def _threshold_losers(self) -> list[Team]:
        return [t for t in self.teams if t.miscommunications >= self.lose_miscommunications]

    def _scores_payload(self) -> list[dict[str, Any]]:
        return [
            {
                "team_id": t.id,
                "team_name": t.name,
                "interceptions": t.interceptions,
                "miscommunications": t.miscommunications,
                "score": self._team_score(t),
            }
            for t in self.teams
        ]

    def _set_game_over(
        self,
        *,
        winners: list[Team],
        losers: list[Team],
        reason: str,
        tied_team_ids: list[int] | None = None,
        draw: bool = False,
    ) -> None:
        self.phase = "game_over"
        self.vote_deadline = None
        self.paused_remaining = None
        self.paused_by_disconnect = False
        self.vote_sessions.clear()
        self.result = {
            "winners": [t.name for t in winners],
            "winner_ids": [t.id for t in winners],
            "losers": [t.name for t in losers],
            "loser_ids": [t.id for t in losers],
            "tied_team_ids": list(tied_team_ids or []),
            "draw": draw,
            "reason": reason,
            "scores": self._scores_payload(),
            "words_public": True,
        }

    def _begin_tiebreaker(self, tied_teams: list[Team], reason: str) -> None:
        self.phase = "tiebreaker"
        self.vote_deadline = None
        self.paused_remaining = None
        self.paused_by_disconnect = False
        self.vote_sessions.clear()
        tied_ids = [t.id for t in tied_teams]
        guesses: dict[str, dict[str, Any]] = {}
        for guessing in tied_teams:
            for target in tied_teams:
                if guessing.id == target.id:
                    continue
                key = f"{guessing.id}:{target.id}"
                auto = [False, False, False, False]
                guesses[key] = {
                    "guessing_team_id": guessing.id,
                    "target_team_id": target.id,
                    "words": ["", "", "", ""],
                    "submitted": False,
                    "auto_matches": auto,
                    "overrides": [None, None, None, None],
                    "final_matches": list(auto),
                    "correct_count": 0,
                }
        self.tiebreak = {
            "tied_team_ids": tied_ids,
            "tied_team_names": [t.name for t in tied_teams],
            "reason": reason,
            "guesses": guesses,
            "all_submitted": False,
            "revealed": False,
        }
        self.result = {
            "winners": [],
            "winner_ids": [],
            "losers": [],
            "loser_ids": [],
            "tied_team_ids": tied_ids,
            "draw": False,
            "reason": reason,
            "scores": self._scores_payload(),
            "words_public": False,
        }

    def _end_of_round_check(self) -> None:
        winners = self._threshold_winners()
        losers = self._threshold_losers()
        round_cap_hit = self.round_num >= MAX_ROUNDS
        threshold_hit = bool(winners or losers)

        if not threshold_hit and not round_cap_hit:
            self._start_next_round()
            return

        clean_winners = [t for t in winners if t not in losers]
        if len(clean_winners) == 1 and not losers:
            self._set_game_over(winners=clean_winners, losers=[], reason="threshold_win")
            return
        if not winners and len(losers) == 1:
            survivors = [t for t in self.teams if t not in losers]
            if len(survivors) == 1:
                self._set_game_over(winners=survivors, losers=losers, reason="threshold_loss")
                return

        reason = "round_cap" if round_cap_hit and not threshold_hit else "score_tiebreak"
        ranked = sorted(self.teams, key=lambda t: self._team_score(t), reverse=True)
        best = self._team_score(ranked[0])
        top = [t for t in ranked if self._team_score(t) == best]
        if len(top) == 1:
            self._set_game_over(
                winners=top,
                losers=losers,
                reason=reason,
            )
            return
        self._begin_tiebreaker(top, reason=reason)

    def _tiebreak_words_visible_to_host(self) -> bool:
        if self.phase == "game_over":
            return True
        if self.phase == "tiebreaker" and self.tiebreak:
            return bool(self.tiebreak["all_submitted"] or self.tiebreak.get("revealed"))
        return False

    def submit_tiebreak_guess(self, player_id: str, target_team_id: int, words: list[str]) -> None:
        if self.phase != "tiebreaker" or not self.tiebreak:
            raise GameError("Not in tiebreaker phase.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise GameError("Player is not on a team.")
        if player.team_id not in self.tiebreak["tied_team_ids"]:
            raise GameError("Your team is not in the tiebreaker.")
        if target_team_id not in self.tiebreak["tied_team_ids"]:
            raise GameError("Invalid tiebreaker target.")
        if target_team_id == player.team_id:
            raise GameError("You cannot guess your own team's words.")

        key = f"{player.team_id}:{target_team_id}"
        entry = self.tiebreak["guesses"].get(key)
        if not entry:
            raise GameError("No tiebreaker guess slot for that target.")
        if entry["submitted"]:
            raise GameError("Tiebreaker guess already submitted.")
        if not isinstance(words, list) or len(words) != 4:
            raise GameError("Enter all 4 secret words.")

        cleaned = [str(w).strip()[:40] for w in words]
        if any(not w for w in cleaned):
            raise GameError("Enter all 4 secret words.")

        target = self.teams[target_team_id]
        auto = [_tiebreak_word_matches(cleaned[i], target.words[i]) for i in range(4)]
        entry["words"] = cleaned
        entry["submitted"] = True
        entry["auto_matches"] = auto
        entry["overrides"] = [None, None, None, None]
        entry["final_matches"] = list(auto)
        entry["correct_count"] = sum(1 for m in auto if m)
        self.tiebreak["all_submitted"] = all(g["submitted"] for g in self.tiebreak["guesses"].values())
        if self.tiebreak["all_submitted"]:
            self.auto_advance_at = time.time() + AUTO_ADVANCE_SECONDS

    def set_tiebreak_override(self, guessing_team_id: int, target_team_id: int, slot: int, matched: bool | None) -> None:
        if self.phase != "tiebreaker" or not self.tiebreak:
            raise GameError("Not in tiebreaker phase.")
        if not self._tiebreak_words_visible_to_host():
            raise GameError("Wait until all teams submit or force reveal before judging.")
        if slot not in (0, 1, 2, 3):
            raise GameError("Invalid word slot.")
        key = f"{guessing_team_id}:{target_team_id}"
        entry = self.tiebreak["guesses"].get(key)
        if not entry or not entry["submitted"]:
            raise GameError("That tiebreaker guess is not ready.")
        entry["overrides"][slot] = matched
        finals = []
        for i in range(4):
            override = entry["overrides"][i]
            finals.append(entry["auto_matches"][i] if override is None else bool(override))
        entry["final_matches"] = finals
        entry["correct_count"] = sum(1 for m in finals if m)

    def finalize_tiebreak(self) -> None:
        if self.phase != "tiebreaker" or not self.tiebreak:
            raise GameError("Not in tiebreaker phase.")
        if not self._tiebreak_words_visible_to_host():
            raise GameError("Wait until every tied team has submitted their guesses.")
        self.auto_advance_at = None

        totals: dict[int, int] = {tid: 0 for tid in self.tiebreak["tied_team_ids"]}
        for entry in self.tiebreak["guesses"].values():
            totals[entry["guessing_team_id"]] += entry["correct_count"]

        best = max(totals.values())
        winner_ids = [tid for tid, score in totals.items() if score == best]
        winners = [self.teams[tid] for tid in winner_ids]
        if len(winners) == 1:
            self._set_game_over(
                winners=winners,
                losers=[],
                reason="tiebreaker",
                tied_team_ids=self.tiebreak["tied_team_ids"],
            )
        else:
            self._set_game_over(
                winners=[],
                losers=[],
                reason="tiebreaker_draw",
                tied_team_ids=self.tiebreak["tied_team_ids"],
                draw=True,
            )
        if self.result is not None:
            self.result["tiebreak_scores"] = [
                {"team_id": tid, "team_name": self.teams[tid].name, "correct": totals[tid]}
                for tid in self.tiebreak["tied_team_ids"]
            ]
            self.result["words_public"] = True

    def update_team_notes(self, player_id: str, notes: str) -> None:
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise GameError("Player is not on a team.")
        if self.encryptor_locked(player_id):
            raise GameError("Encryptors stay silent while writing or decoding their own clues.")
        if not isinstance(notes, str):
            raise GameError("Invalid notes.")
        self.teams[player.team_id].notes = notes[:4000]

    def send_team_chat(self, player_id: str, text: str, kind: str = "text") -> None:
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise GameError("Join a team first to chat.")
        if self.encryptor_locked(player_id):
            raise GameError("Encryptors stay silent while writing or decoding their own clues.")
        if not isinstance(text, str):
            raise GameError("Invalid chat message.")
        clean = text.strip()[:160]
        if not clean:
            return
        team = self.teams[player.team_id]
        team.chat_messages.append(
            {
                "id": str(uuid.uuid4())[:8],
                "player_public_id": player.public_id,
                "player_name": player.name,
                "text": clean,
                "kind": "quick" if kind == "quick" else "text",
                "ts": time.time(),
            }
        )
        if len(team.chat_messages) > 60:
            team.chat_messages = team.chat_messages[-60:]

    # ------------------------------------------------------------------
    # Serialization (Strict Secret & Identity Isolation)
    # ------------------------------------------------------------------

    def _timer_payload(self) -> dict[str, Any]:
        remaining = None
        if self.phase == "voting":
            if self.paused_remaining is not None:
                remaining = int(round(self.paused_remaining))
            elif self.vote_deadline is not None:
                remaining = max(0, int(round(self.vote_deadline - time.time())))
        auto_in = None
        if self.auto_advance_at is not None:
            auto_in = max(0, int(round(self.auto_advance_at - time.time())))
        return {
            "vote_seconds": self.vote_seconds,
            "remaining_seconds": remaining,
            "auto_advance_in": auto_in,
            "paused": self.paused_remaining is not None or self.paused_by_disconnect,
            "paused_by_disconnect": self.paused_by_disconnect,
        }

    def _game_status(self) -> dict[str, Any]:
        mid_round = self.phase in ("giving_hints", "voting", "turn_reveal")
        winners = [t.name for t in self._threshold_winners()]
        losers = [t.name for t in self._threshold_losers()]
        game_over = self.phase == "game_over"
        return {
            "winners": (self.result or {}).get("winners", winners if not mid_round else []),
            "losers": (self.result or {}).get("losers", losers if not mid_round else []),
            "game_over": game_over,
            "win_interceptions": self.win_interceptions,
            "lose_miscommunications": self.lose_miscommunications,
            "max_rounds": MAX_ROUNDS,
            "pending_winners": winners,
            "pending_losers": losers,
            "draw": bool((self.result or {}).get("draw")),
            "reason": (self.result or {}).get("reason"),
        }

    def _public_hints_for(self, t: Team) -> list[str] | None:
        if self.phase in ("voting", "turn_reveal") and (t.id == self.active_team_idx or t.turn_revealed):
            return list(t.current_hints) if t.current_hints else None
        return None

    def _public_code_for(self, t: Team) -> str | None:
        if self.phase in ("voting", "turn_reveal", "tiebreaker", "game_over") and t.turn_revealed:
            return "".join(t.current_code) if t.current_code else None
        return None

    def _active_team_payload(self) -> dict[str, Any] | None:
        if self.phase in ("lobby", "tiebreaker", "game_over") or not self.teams:
            return None
        team = self.teams[self.active_team_idx]
        encryptor_name = self.players[team.encryptor_id].name if team.encryptor_id in self.players else None
        return {
            "id": team.id,
            "name": team.name,
            "encryptor_name": encryptor_name,
            "hints_submitted": team.current_hints is not None,
        }

    def _reveal_payload(self, viewer_team_id: int | None = None) -> dict[str, Any] | None:
        if self.phase != "turn_reveal" or not self.teams:
            return None
        target = self.teams[self.active_team_idx]
        if not target.history:
            return None
        latest = target.history[-1]
        code_digits = list(latest.get("code_digits") or list(latest["code"]))
        own_guess = None
        intercepts = []
        for g in latest.get("guesses", []):
            g_digits = list(g.get("guess_digits") or list(g["guess"]))
            no_attempt = bool(g.get("no_attempt"))
            item = {
                "guessing_team_id": g["guessing_team_id"],
                "guessing_team_name": g["guessing_team_name"],
                "guess": g["guess"],
                "guess_digits": g_digits,
                "correct": g["correct"],
                "no_attempt": no_attempt,
                "practice": bool(g.get("practice")),
                "is_own_team": g.get("is_own_team", g["guessing_team_id"] == target.id),
                "digit_matches": [
                    (not no_attempt) and i < len(code_digits) and i < len(g_digits) and g_digits[i] == code_digits[i]
                    for i in range(3)
                ],
            }
            if item["is_own_team"]:
                own_guess = item
            else:
                intercepts.append(item)

        personal = None
        if viewer_team_id is not None:
            if viewer_team_id == target.id:
                if own_guess:
                    if own_guess["no_attempt"]:
                        personal = {
                            "kind": "no_attempt",
                            "text": "No attempt (voter disconnected — no penalty)",
                            "positive": True,
                        }
                    else:
                        personal = {
                            "kind": "decrypt_hit" if own_guess["correct"] else "miscommunication",
                            "text": "Your team cracked it!" if own_guess["correct"] else "Miscommunication",
                            "positive": own_guess["correct"],
                        }
                intercepted_by = [i for i in intercepts if i["correct"] and not i["practice"]]
                if intercepted_by:
                    names = ", ".join(i["guessing_team_name"] for i in intercepted_by)
                    personal = {
                        "kind": "got_intercepted",
                        "text": f"{names} intercepted you!",
                        "positive": False,
                    }
            else:
                mine = next((i for i in intercepts if i["guessing_team_id"] == viewer_team_id), None)
                if mine:
                    if mine["no_attempt"]:
                        personal = {
                            "kind": "no_attempt",
                            "text": f"No intercept attempt on {target.name}",
                            "positive": False,
                        }
                    elif mine["practice"]:
                        personal = {
                            "kind": "practice_hit" if mine["correct"] else "practice_miss",
                            "text": (
                                f"You cracked {target.name}'s code! (Round 1: no token)"
                                if mine["correct"]
                                else f"Missed {target.name}'s code (Round 1: no penalty)"
                            ),
                            "positive": mine["correct"],
                        }
                    else:
                        personal = {
                            "kind": "intercept_hit" if mine["correct"] else "intercept_miss",
                            "text": f"You intercepted {target.name}!" if mine["correct"] else f"Missed intercepting {target.name}",
                            "positive": mine["correct"],
                        }

        return {
            "target_team_id": target.id,
            "target_team_name": target.name,
            "code": latest["code"],
            "code_digits": code_digits,
            "hints": list(latest.get("hints") or []),
            "encryptor_name": latest.get("encryptor_name", ""),
            "own_guess": own_guess,
            "intercepts": intercepts,
            "personal": personal,
        }

    def _vote_progress_payload(
        self,
        hide_own_team_for_team_id: int | None = None,
    ) -> list[dict[str, Any]]:
        if self.phase not in ("voting", "turn_reveal"):
            return []
        out = []
        for (g_id, t_id), s in sorted(self.vote_sessions.items()):
            voters = self.eligible_voters(g_id, t_id, connected_only=True)
            # Sealed encryptor gets no in-progress vote counts for their own team's code
            if (
                self.phase == "voting"
                and hide_own_team_for_team_id is not None
                and g_id == t_id == hide_own_team_for_team_id
            ):
                out.append(
                    {
                        "guessing_team_id": g_id,
                        "guessing_team_name": self.teams[g_id].name,
                        "target_team_id": t_id,
                        "target_team_name": self.teams[t_id].name,
                        "is_own_team": True,
                        "locked": s.locked,
                    }
                )
                continue
            out.append(
                {
                    "guessing_team_id": g_id,
                    "guessing_team_name": self.teams[g_id].name,
                    "target_team_id": t_id,
                    "target_team_name": self.teams[t_id].name,
                    "is_own_team": g_id == t_id,
                    "locked": s.locked,
                    "agreed_count": len(s.agreed_by),
                    "required_count": len(voters),
                }
            )
        return out

    def _tiebreak_payload(self, for_host: bool = False, viewer_team_id: int | None = None) -> dict[str, Any] | None:
        if not self.tiebreak:
            return None
        words_public = self.phase == "game_over" or bool((self.result or {}).get("words_public"))
        host_revealed = self._tiebreak_words_visible_to_host()
        guesses_out = []
        for key, entry in self.tiebreak["guesses"].items():
            show_guess_words = (
                (for_host and host_revealed)
                or words_public
                or (viewer_team_id is not None and entry["guessing_team_id"] == viewer_team_id)
            )
            show_target_words = (for_host and host_revealed) or words_public
            show_scoring = (for_host and host_revealed) or words_public
            target_words = list(self.teams[entry["target_team_id"]].words) if show_target_words else None
            guesses_out.append(
                {
                    "key": key,
                    "guessing_team_id": entry["guessing_team_id"],
                    "guessing_team_name": self.teams[entry["guessing_team_id"]].name,
                    "target_team_id": entry["target_team_id"],
                    "target_team_name": self.teams[entry["target_team_id"]].name,
                    "submitted": entry["submitted"],
                    "words": list(entry["words"]) if show_guess_words and entry["submitted"] else None,
                    "target_words": target_words,
                    "auto_matches": list(entry["auto_matches"]) if entry["submitted"] and show_scoring else None,
                    "overrides": list(entry["overrides"]) if for_host and host_revealed and entry["submitted"] else None,
                    "final_matches": list(entry["final_matches"]) if entry["submitted"] and show_scoring else None,
                    "correct_count": entry["correct_count"] if entry["submitted"] and show_scoring else None,
                }
            )
        return {
            "tied_team_ids": list(self.tiebreak["tied_team_ids"]),
            "tied_team_names": list(self.tiebreak["tied_team_names"]),
            "reason": self.tiebreak["reason"],
            "all_submitted": self.tiebreak["all_submitted"],
            "revealed": bool(self.tiebreak.get("revealed")),
            "guesses": guesses_out,
            "my_targets": [
                {
                    "target_team_id": g["target_team_id"],
                    "target_team_name": g["target_team_name"],
                    "submitted": g["submitted"],
                    "words": g["words"],
                }
                for g in guesses_out
                if viewer_team_id is not None and g["guessing_team_id"] == viewer_team_id
            ]
            if viewer_team_id is not None
            else [],
        }

    def serialize_for_host(self) -> dict[str, Any]:
        """Public dashboard state: NEVER includes secret words early, tokens, internal player ids, or team chat."""
        host_words_visible = self._tiebreak_words_visible_to_host()
        teams_out = []
        for t in self.teams:
            members = [
                {
                    "public_id": p.public_id,
                    "display_index": idx + 1,
                    "name": p.name,
                    "connected": p.connected,
                    "is_encryptor": p.id == t.encryptor_id,
                }
                for idx, p in enumerate(self.team_players(t.id))
            ]
            vote_status = []
            if self.phase in ("voting", "turn_reveal"):
                for (g_id, target_id), s in self.vote_sessions.items():
                    if g_id == t.id:
                        voters = self.eligible_voters(g_id, target_id, connected_only=True)
                        vote_status.append(
                            {
                                "target_team_id": target_id,
                                "target_team_name": self.teams[target_id].name,
                                "locked": s.locked,
                                "agreed_count": len(s.agreed_by),
                                "required_count": len(voters),
                            }
                        )
            teams_out.append(
                {
                    "id": t.id,
                    "name": t.name,
                    "interceptions": t.interceptions,
                    "miscommunications": t.miscommunications,
                    "score": self._team_score(t),
                    "players": members,
                    "encryptor_name": self.players[t.encryptor_id].name if t.encryptor_id in self.players else None,
                    "hints_submitted": t.current_hints is not None,
                    "current_hints": self._public_hints_for(t),
                    "revealed_code": self._public_code_for(t),
                    "turn_revealed": t.turn_revealed,
                    "vote_status": vote_status,
                    "history": t.history,
                    "words": list(t.words) if host_words_visible else None,
                }
            )

        unassigned = [
            {
                "public_id": p.public_id,
                "display_index": idx + 1,
                "name": p.name,
                "connected": p.connected,
            }
            for idx, p in enumerate(p for p in self.players.values() if p.team_id is None)
        ]

        readiness = self._lobby_readiness()
        stalled = self._stalled_sessions()

        return {
            "role": "host",
            "phase": self.phase,
            "round_num": self.round_num,
            "clue_mode": self.clue_mode,
            "active_team_idx": self.active_team_idx,
            "active_team_name": self.teams[self.active_team_idx].name if self.teams and self.phase not in ("lobby", "tiebreaker", "game_over") else None,
            "active_team": self._active_team_payload(),
            "has_more_teams_in_round": (self.active_team_idx + 1 < len(self.teams)) if self.phase == "turn_reveal" else False,
            "num_teams": self.num_teams,
            "timer": self._timer_payload(),
            "status": self._game_status(),
            "reveal": self._reveal_payload(),
            "vote_progress": self._vote_progress_payload(),
            "waiting_for_players": stalled,
            "tiebreak": self._tiebreak_payload(for_host=True),
            "result": self.result,
            "unassigned_players": unassigned,
            "teams": teams_out,
            "lobby": {
                "vote_seconds": self.vote_seconds,
                "win_interceptions": self.win_interceptions,
                "lose_miscommunications": self.lose_miscommunications,
                "clue_mode": self.clue_mode,
                "team_names": list(self.team_names[: self.num_teams]),
                "can_start": readiness["can_start"],
                "start_errors": readiness["start_errors"],
                "team_warnings": readiness["team_warnings"],
                "disconnected_count": readiness["disconnected_count"],
            },
        }

    def serialize_for_player(self, player_id: str) -> dict[str, Any]:
        """Player-scoped state: NEVER includes other players' ids, tokens, or opposing keywords."""
        player = self.players.get(player_id)
        if not player:
            return {"role": "player", "registered": False, "phase": self.phase}

        my_team = self.teams[player.team_id] if player.team_id is not None and player.team_id < len(self.teams) else None
        is_encryptor = bool(my_team and my_team.encryptor_id == player_id)
        locked = self.encryptor_locked(player_id)

        public_teams = []
        for t in self.teams:
            public_teams.append(
                {
                    "id": t.id,
                    "name": t.name,
                    "interceptions": t.interceptions,
                    "miscommunications": t.miscommunications,
                    "score": self._team_score(t),
                    "players": [
                        {
                            "public_id": p.public_id,
                            "display_index": idx + 1,
                            "name": p.name,
                            "connected": p.connected,
                            "is_encryptor": p.id == t.encryptor_id,
                        }
                        for idx, p in enumerate(self.team_players(t.id))
                    ],
                    "encryptor_name": self.players[t.encryptor_id].name if t.encryptor_id in self.players else None,
                    "hints_submitted": t.current_hints is not None,
                    "current_hints": self._public_hints_for(t),
                    "revealed_code": self._public_code_for(t),
                    "turn_revealed": t.turn_revealed,
                    "history": t.history,
                    "words": list(t.words) if self.phase == "game_over" else None,
                }
            )

        my_votes = []
        if my_team and self.phase in ("voting", "turn_reveal"):
            for (g_id, t_id), s in self.vote_sessions.items():
                if g_id != my_team.id:
                    continue
                # Fix 3: leave own team's in-progress draft and vote data out of Encryptor's payload until reveal
                if self.phase == "voting" and is_encryptor and t_id == my_team.id:
                    continue
                voters = self.eligible_voters(g_id, t_id, connected_only=True)
                can_vote = player_id in voters and not s.locked and self.phase == "voting"
                my_votes.append(
                    {
                        "target_team_id": t_id,
                        "target_team_name": self.teams[t_id].name,
                        "is_own_team": t_id == my_team.id,
                        "can_vote": can_vote,
                        "draft": list(s.draft),
                        "agreed_by": [self.players[pid].name for pid in s.agreed_by if pid in self.players],
                        "i_agreed": player_id in s.agreed_by,
                        "required_count": len(voters),
                        "locked": s.locked,
                    }
                )

        # In sequential mode, only reveal my_code to Encryptor once their team's turn begins
        show_my_code = False
        if my_team and is_encryptor and self.phase not in ("lobby", "tiebreaker", "game_over"):
            if self.clue_mode == "simultaneous":
                show_my_code = True
            else:
                show_my_code = (
                    self.active_team_idx == my_team.id
                    or my_team.current_hints is not None
                    or my_team.turn_revealed
                )

        my_submitted_hints = list(my_team.current_hints) if (my_team and my_team.current_hints and is_encryptor) else None

        hide_own_progress_team = my_team.id if (my_team and is_encryptor and self.phase == "voting") else None

        return {
            "role": "player",
            "registered": True,
            "phase": self.phase,
            "round_num": self.round_num,
            "clue_mode": self.clue_mode,
            "active_team_idx": self.active_team_idx,
            "active_team_name": self.teams[self.active_team_idx].name if self.teams and self.phase not in ("lobby", "tiebreaker", "game_over") else None,
            "active_team": self._active_team_payload(),
            "has_more_teams_in_round": (self.active_team_idx + 1 < len(self.teams)) if self.phase == "turn_reveal" else False,
            "timer": self._timer_payload(),
            "status": self._game_status(),
            "reveal": self._reveal_payload(viewer_team_id=player.team_id),
            "vote_progress": self._vote_progress_payload(hide_own_team_for_team_id=hide_own_progress_team),
            "waiting_for_players": self._stalled_sessions(),
            "tiebreak": self._tiebreak_payload(for_host=False, viewer_team_id=player.team_id),
            "result": self.result,
            "player": {
                "id": player.id,
                "public_id": player.public_id,
                "name": player.name,
                "team_id": player.team_id,
                "team_locked": self.phase != "lobby",
                "is_encryptor": is_encryptor,
                "encryptor_locked": locked,
            },
            "my_team": {
                "id": my_team.id,
                "name": my_team.name,
                "words": list(my_team.words),
                "notes": my_team.notes,
                "my_code": "".join(my_team.current_code) if show_my_code else None,
                "hints_submitted": my_team.current_hints is not None,
                "my_hints": my_submitted_hints,
                "used_clues": sorted(self._used_clues_for_team(my_team)),
                "chat": list(my_team.chat_messages),
                "turn_revealed": my_team.turn_revealed,
            }
            if my_team
            else None,
            "my_votes": my_votes,
            "teams": public_teams,
        }
