"""Decrypto LAN multiplayer game engine with Wavelength-style consensus voting."""

from __future__ import annotations

import random
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_TEAM_NAMES = ["Cyan Team", "Coral Team", "Violet Team", "Gold Team", "Emerald Team"]
VALID_DIGITS = ("1", "2", "3", "4")
MAX_ROUNDS = 8
CLUE_MODES = ("sequential", "simultaneous")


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


@dataclass
class Player:
    id: str
    name: str
    team_id: int | None = None
    connected: bool = True


@dataclass
class VoteSession:
    guessing_team_id: int
    target_team_id: int
    draft: list[str | None] = field(default_factory=lambda: [None, None, None])
    agreed_by: set[str] = field(default_factory=set)
    locked: bool = False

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
        self.team_names: list[str] = list(DEFAULT_TEAM_NAMES[:2])
        self.vote_seconds: int | None = 60
        self.win_interceptions: int = 2
        self.lose_miscommunications: int = 2
        self.clue_mode: str = "sequential"
        self.vote_deadline: float | None = None
        self.paused_remaining: float | None = None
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
        while len(self.team_names) < self.num_teams:
            idx = len(self.team_names)
            self.team_names.append(DEFAULT_TEAM_NAMES[idx] if idx < len(DEFAULT_TEAM_NAMES) else f"Team {idx + 1}")
        self.teams = [Team(id=i, name=self.team_names[i]) for i in range(self.num_teams)]
        for p in self.players.values():
            if p.team_id is not None and p.team_id >= self.num_teams:
                p.team_id = None

    def join_player(self, name: str, player_id: str | None = None) -> Player:
        clean_name = name.strip()[:24]
        if not clean_name:
            raise ValueError("Player name cannot be empty.")

        if player_id and player_id in self.players:
            player = self.players[player_id]
            player.name = clean_name
            player.connected = True
            return player

        if self.phase != "lobby":
            raise ValueError("Game already in progress. Ask the host to reset to lobby.")

        pid = player_id or str(uuid.uuid4())
        player = Player(id=pid, name=clean_name, team_id=None, connected=True)
        self.players[pid] = player
        return player

    def set_connected(self, player_id: str, connected: bool) -> None:
        if player_id in self.players:
            self.players[player_id].connected = connected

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
            raise ValueError("Cannot reconfigure teams after the game has started.")
        if num_teams is not None:
            if not 2 <= num_teams <= 5:
                raise ValueError("Number of teams must be between 2 and 5.")
            self.num_teams = num_teams
        if team_names is not None:
            cleaned = [n.strip()[:24] or f"Team {i + 1}" for i, n in enumerate(team_names)]
            self.team_names = cleaned
        if vote_seconds != "UNCHANGED":
            if vote_seconds is None or vote_seconds == 0:
                self.vote_seconds = None
            else:
                sec = int(vote_seconds)
                if sec < 10 or sec > 600:
                    raise ValueError("Vote timer must be between 10 and 600 seconds (or off).")
                self.vote_seconds = sec
        if win_interceptions is not None:
            val = int(win_interceptions)
            if not 1 <= val <= 10:
                raise ValueError("Interceptions to win must be between 1 and 10.")
            self.win_interceptions = val
        if lose_miscommunications is not None:
            val = int(lose_miscommunications)
            if not 1 <= val <= 10:
                raise ValueError("Miscommunications to lose must be between 1 and 10.")
            self.lose_miscommunications = val
        if clue_mode is not None:
            mode = str(clue_mode).strip().lower()
            if mode not in CLUE_MODES:
                raise ValueError("Clue mode must be sequential or simultaneous.")
            self.clue_mode = mode
        self._rebuild_lobby_teams()

    def assign_player_team(self, player_id: str, team_id: int | None) -> None:
        if self.phase != "lobby":
            raise ValueError("Teams are locked once the game starts.")
        if player_id not in self.players:
            raise ValueError("Unknown player.")
        if team_id is not None and not (0 <= team_id < self.num_teams):
            raise ValueError("Invalid team.")
        self.players[player_id].team_id = team_id

    def randomize_teams(self) -> None:
        if self.phase != "lobby":
            raise ValueError("Teams are locked once the game starts.")
        pids = list(self.players.keys())
        self.rng.shuffle(pids)
        for idx, pid in enumerate(pids):
            self.players[pid].team_id = idx % self.num_teams

    def team_players(self, team_id: int) -> list[Player]:
        return [p for p in self.players.values() if p.team_id == team_id]

    # ------------------------------------------------------------------
    # Game Lifecycle
    # ------------------------------------------------------------------

    def start_game(self) -> None:
        if self.phase != "lobby":
            raise ValueError("Game is already running.")
        for t in self.teams:
            if len(self.team_players(t.id)) == 0:
                raise ValueError(f"{t.name} needs at least 1 player before starting.")

        needed_words = 4 * self.num_teams
        if len(self.wordlist) < needed_words:
            raise ValueError("Not enough words in wordlist.")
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
        self.round_num = 0
        self._start_next_round()

    def reset_to_lobby(self) -> None:
        self.phase = "lobby"
        self.round_num = 0
        self.active_team_idx = 0
        self.vote_deadline = None
        self.paused_remaining = None
        self.vote_sessions.clear()
        self.result = None
        self.tiebreak = None
        self._rebuild_lobby_teams()

    def _start_next_round(self) -> None:
        self.round_num += 1
        self.active_team_idx = 0
        self.phase = "giving_hints"
        self.vote_deadline = None
        self.paused_remaining = None
        self.vote_sessions.clear()
        self.result = None
        self.tiebreak = None

        for team in self.teams:
            members = self.team_players(team.id)
            team.encryptor_id = members[(self.round_num - 1) % len(members)].id
            team.current_code = self.rng.sample(list(VALID_DIGITS), 3)
            team.current_hints = None
            team.turn_revealed = False

    def take_encryptor(self, player_id: str) -> None:
        if self.phase != "giving_hints":
            raise ValueError("Encryptor can only be changed before clues are submitted.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise ValueError("Player is not on a team.")
        team = self.teams[player.team_id]
        if self.clue_mode == "sequential" and team.id != self.active_team_idx:
            raise ValueError("It is not your team's turn to give clues.")
        if team.current_hints is not None:
            raise ValueError("Your team has already submitted clues for this round.")
        team.encryptor_id = player_id

    def submit_hints(self, player_id: str, hints: list[str]) -> None:
        if self.phase != "giving_hints":
            raise ValueError("Not in clue-giving phase.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise ValueError("Player is not on a team.")
        team = self.teams[player.team_id]
        if self.clue_mode == "sequential" and team.id != self.active_team_idx:
            raise ValueError("It is not your team's turn to give clues.")
        if team.encryptor_id != player_id:
            raise ValueError("Only this round's Encryptor can submit clues.")
        if team.current_hints is not None:
            raise ValueError("Clues already submitted for this round.")
        cleaned = [h.strip()[:40] for h in hints]
        if len(cleaned) != 3 or any(not h for h in cleaned):
            raise ValueError("Please enter all 3 clues.")

        team.current_hints = cleaned

        if self.clue_mode == "sequential":
            self._enter_voting_for_team(self.active_team_idx)
        elif all(t.current_hints is not None for t in self.teams):
            self._enter_voting_for_team(0)

    def encryptor_locked(self, player_id: str) -> bool:
        """True while this player is the encryptor and their team's turn is not yet revealed."""
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            return False
        if self.phase in ("lobby", "tiebreaker", "game_over"):
            return False
        team = self.teams[player.team_id]
        if team.encryptor_id != player_id:
            return False
        return not team.turn_revealed

    # ------------------------------------------------------------------
    # Wavelength-Style Consensus Voting (One Active Team at a Time)
    # ------------------------------------------------------------------

    def eligible_voters(self, guessing_team_id: int, target_team_id: int) -> list[str]:
        members = self.team_players(guessing_team_id)
        if guessing_team_id == target_team_id:
            encryptor_id = self.teams[guessing_team_id].encryptor_id
            return [p.id for p in members if p.id != encryptor_id]
        return [p.id for p in members]

    def _enter_voting_for_team(self, team_idx: int) -> None:
        self.active_team_idx = team_idx
        self.phase = "voting"
        self.vote_sessions.clear()
        self.paused_remaining = None
        self.vote_deadline = (time.time() + self.vote_seconds) if self.vote_seconds else None

        target = self.teams[team_idx]
        if target.current_hints is None:
            target.current_hints = ["(skipped)", "(skipped)", "(skipped)"]

        for g_team in self.teams:
            if self.round_num == 1 and g_team.id != target.id:
                continue  # Round 1: only the active team decrypts its own code
            voters = self.eligible_voters(g_team.id, target.id)
            session = VoteSession(guessing_team_id=g_team.id, target_team_id=target.id)
            if not voters:
                session.draft = list(target.current_code)
                session.locked = True
            self.vote_sessions[(g_team.id, target.id)] = session

        if all(s.locked for s in self.vote_sessions.values()):
            self._resolve_active_turn()

    def update_vote_draft(self, player_id: str, target_team_id: int, slot: int, digit: str | None) -> None:
        if self.phase != "voting":
            raise ValueError("Not in voting phase.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise ValueError("Player is not on a team.")
        key = (player.team_id, target_team_id)
        session = self.vote_sessions.get(key)
        if not session:
            raise ValueError("No active vote for that team.")
        if player_id not in self.eligible_voters(player.team_id, target_team_id):
            raise ValueError("Encryptor cannot vote on their own team's code.")
        if session.locked:
            raise ValueError("This vote is already locked in.")
        if slot not in (0, 1, 2):
            raise ValueError("Invalid code slot.")
        if digit is not None and digit not in VALID_DIGITS:
            raise ValueError("Digit must be 1, 2, 3, or 4.")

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
            raise ValueError("Not in voting phase.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise ValueError("Player is not on a team.")
        key = (player.team_id, target_team_id)
        session = self.vote_sessions.get(key)
        if not session:
            raise ValueError("No active vote for that team.")
        voters = self.eligible_voters(player.team_id, target_team_id)
        if player_id not in voters:
            raise ValueError("Encryptor cannot vote on their own team's code.")
        if session.locked:
            return
        if not session.is_valid_draft():
            raise ValueError("Pick 3 unique digits (1-4) before locking in.")

        if player_id in session.agreed_by:
            session.agreed_by.remove(player_id)
        else:
            session.agreed_by.add(player_id)

        if set(voters).issubset(session.agreed_by):
            session.locked = True

        if all(s.locked for s in self.vote_sessions.values()):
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
        now = time.time()
        if self.paused_remaining is None:
            if self.vote_deadline is not None:
                self.paused_remaining = max(0.0, self.vote_deadline - now)
                self.vote_deadline = None
        else:
            self.vote_deadline = now + self.paused_remaining
            self.paused_remaining = None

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
            for session in self.vote_sessions.values():
                session.locked = True
            self._resolve_active_turn()

    def _resolve_active_turn(self) -> None:
        self.phase = "turn_reveal"
        self.vote_deadline = None
        self.paused_remaining = None

        target = self.teams[self.active_team_idx]
        target.turn_revealed = True
        guesses_out: list[dict[str, Any]] = []

        for (g_id, t_id), session in self.vote_sessions.items():
            if t_id != target.id:
                continue
            guessing = self.teams[g_id]
            guess_digits = [d or "?" for d in session.draft]
            correct = session.is_valid_draft() and guess_digits == target.current_code
            if g_id == target.id:
                if not correct and len(self.eligible_voters(g_id, target.id)) > 0:
                    guessing.miscommunications += 1
            else:
                if correct:
                    guessing.interceptions += 1
            guesses_out.append(
                {
                    "guessing_team_id": g_id,
                    "guessing_team_name": guessing.name,
                    "guess": "".join(guess_digits),
                    "guess_digits": guess_digits,
                    "correct": correct,
                    "is_own_team": g_id == target.id,
                }
            )

        # Own team first, then intercepts in team order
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

    def advance_next(self) -> None:
        if self.phase != "turn_reveal":
            raise ValueError("Can only advance after the active team's code is revealed.")
        if self.active_team_idx + 1 < len(self.teams):
            next_idx = self.active_team_idx + 1
            if self.clue_mode == "sequential":
                self.active_team_idx = next_idx
                self.phase = "giving_hints"
                self.vote_deadline = None
                self.paused_remaining = None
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

        # Unique clean winner: won and did not also lose
        clean_winners = [t for t in winners if t not in losers]
        if len(clean_winners) == 1 and not losers:
            self._set_game_over(winners=clean_winners, losers=[], reason="threshold_win")
            return
        if not winners and len(losers) == 1:
            # Only one team lost → the other non-losing teams win (2-team: the other team)
            survivors = [t for t in self.teams if t not in losers]
            if len(survivors) == 1:
                self._set_game_over(winners=survivors, losers=losers, reason="threshold_loss")
                return

        # Multiple end conditions, round-cap, or ambiguous → score ranking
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

    def submit_tiebreak_guess(self, player_id: str, target_team_id: int, words: list[str]) -> None:
        if self.phase != "tiebreaker" or not self.tiebreak:
            raise ValueError("Not in tiebreaker phase.")
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise ValueError("Player is not on a team.")
        if player.team_id not in self.tiebreak["tied_team_ids"]:
            raise ValueError("Your team is not in the tiebreaker.")
        if target_team_id not in self.tiebreak["tied_team_ids"]:
            raise ValueError("Invalid tiebreaker target.")
        if target_team_id == player.team_id:
            raise ValueError("You cannot guess your own team's words.")

        key = f"{player.team_id}:{target_team_id}"
        entry = self.tiebreak["guesses"].get(key)
        if not entry:
            raise ValueError("No tiebreaker guess slot for that target.")
        if entry["submitted"]:
            raise ValueError("Tiebreaker guess already submitted.")

        cleaned = [w.strip()[:40] for w in words]
        if len(cleaned) != 4 or any(not w for w in cleaned):
            raise ValueError("Enter all 4 secret words.")

        target = self.teams[target_team_id]
        auto = [_norm_word(cleaned[i]) == _norm_word(target.words[i]) for i in range(4)]
        entry["words"] = cleaned
        entry["submitted"] = True
        entry["auto_matches"] = auto
        entry["overrides"] = [None, None, None, None]
        entry["final_matches"] = list(auto)
        entry["correct_count"] = sum(1 for m in auto if m)
        self.tiebreak["all_submitted"] = all(g["submitted"] for g in self.tiebreak["guesses"].values())

    def set_tiebreak_override(self, guessing_team_id: int, target_team_id: int, slot: int, matched: bool | None) -> None:
        if self.phase != "tiebreaker" or not self.tiebreak:
            raise ValueError("Not in tiebreaker phase.")
        if slot not in (0, 1, 2, 3):
            raise ValueError("Invalid word slot.")
        key = f"{guessing_team_id}:{target_team_id}"
        entry = self.tiebreak["guesses"].get(key)
        if not entry or not entry["submitted"]:
            raise ValueError("That tiebreaker guess is not ready.")
        entry["overrides"][slot] = matched
        finals = []
        for i in range(4):
            override = entry["overrides"][i]
            finals.append(entry["auto_matches"][i] if override is None else bool(override))
        entry["final_matches"] = finals
        entry["correct_count"] = sum(1 for m in finals if m)

    def finalize_tiebreak(self) -> None:
        if self.phase != "tiebreaker" or not self.tiebreak:
            raise ValueError("Not in tiebreaker phase.")
        if not self.tiebreak["all_submitted"]:
            raise ValueError("Wait until every tied team has submitted their guesses.")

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
            raise ValueError("Player is not on a team.")
        if self.encryptor_locked(player_id):
            raise ValueError("Encryptors stay silent until their code is revealed.")
        self.teams[player.team_id].notes = notes[:4000]

    def send_team_chat(self, player_id: str, text: str, kind: str = "text") -> None:
        player = self.players.get(player_id)
        if not player or player.team_id is None:
            raise ValueError("Join a team first to chat.")
        if self.encryptor_locked(player_id):
            raise ValueError("Encryptors stay silent until their code is revealed.")
        clean = text.strip()[:160]
        if not clean:
            return
        team = self.teams[player.team_id]
        team.chat_messages.append(
            {
                "id": str(uuid.uuid4())[:8],
                "player_id": player.id,
                "player_name": player.name,
                "text": clean,
                "kind": "quick" if kind == "quick" else "text",
                "ts": time.time(),
            }
        )
        if len(team.chat_messages) > 60:
            team.chat_messages = team.chat_messages[-60:]

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def _timer_payload(self) -> dict[str, Any]:
        remaining = None
        if self.phase == "voting":
            if self.paused_remaining is not None:
                remaining = int(round(self.paused_remaining))
            elif self.vote_deadline is not None:
                remaining = max(0, int(round(self.vote_deadline - time.time())))
        return {
            "vote_seconds": self.vote_seconds,
            "remaining_seconds": remaining,
            "paused": self.paused_remaining is not None,
        }

    def _game_status(self) -> dict[str, Any]:
        mid_round_thresholds = False
        if self.phase in ("giving_hints", "voting", "turn_reveal"):
            # Thresholds only resolve at end of round — keep game_over false mid-round
            mid_round_thresholds = True
        winners = [t.name for t in self._threshold_winners()]
        losers = [t.name for t in self._threshold_losers()]
        game_over = self.phase == "game_over"
        return {
            "winners": (self.result or {}).get("winners", winners if not mid_round_thresholds else []),
            "losers": (self.result or {}).get("losers", losers if not mid_round_thresholds else []),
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
        if self.phase in ("tiebreaker", "game_over") and t.history:
            return None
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
            item = {
                "guessing_team_id": g["guessing_team_id"],
                "guessing_team_name": g["guessing_team_name"],
                "guess": g["guess"],
                "guess_digits": list(g.get("guess_digits") or list(g["guess"])),
                "correct": g["correct"],
                "is_own_team": g.get("is_own_team", g["guessing_team_id"] == target.id),
                "digit_matches": [
                    (g.get("guess_digits") or list(g["guess"]))[i] == code_digits[i]
                    if i < len(code_digits) and i < len(g.get("guess_digits") or list(g["guess"]))
                    else False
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
                    personal = {
                        "kind": "decrypt_hit" if own_guess["correct"] else "miscommunication",
                        "text": "Your team cracked it!" if own_guess["correct"] else "Miscommunication",
                        "positive": own_guess["correct"],
                    }
                intercepted_by = [i for i in intercepts if i["correct"]]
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

    def _vote_progress_payload(self) -> list[dict[str, Any]]:
        if self.phase not in ("voting", "turn_reveal"):
            return []
        out = []
        for (g_id, t_id), s in sorted(self.vote_sessions.items()):
            voters = self.eligible_voters(g_id, t_id)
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
        words_public = bool((self.result or {}).get("words_public")) or self.phase == "game_over"
        guesses_out = []
        for key, entry in self.tiebreak["guesses"].items():
            show_words = for_host or words_public or (
                viewer_team_id is not None and entry["guessing_team_id"] == viewer_team_id
            )
            target_words = None
            if for_host or words_public:
                target_words = list(self.teams[entry["target_team_id"]].words)
            guesses_out.append(
                {
                    "key": key,
                    "guessing_team_id": entry["guessing_team_id"],
                    "guessing_team_name": self.teams[entry["guessing_team_id"]].name,
                    "target_team_id": entry["target_team_id"],
                    "target_team_name": self.teams[entry["target_team_id"]].name,
                    "submitted": entry["submitted"],
                    "words": list(entry["words"]) if show_words and entry["submitted"] else None,
                    "target_words": target_words,
                    "auto_matches": list(entry["auto_matches"]) if entry["submitted"] and (for_host or words_public) else None,
                    "overrides": list(entry["overrides"]) if for_host and entry["submitted"] else None,
                    "final_matches": list(entry["final_matches"]) if entry["submitted"] and (for_host or words_public) else None,
                    "correct_count": entry["correct_count"] if entry["submitted"] and (for_host or words_public) else None,
                }
            )
        return {
            "tied_team_ids": list(self.tiebreak["tied_team_ids"]),
            "tied_team_names": list(self.tiebreak["tied_team_names"]),
            "reason": self.tiebreak["reason"],
            "all_submitted": self.tiebreak["all_submitted"],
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

    def _team_public_words(self, team: Team) -> list[str] | None:
        if self.phase == "game_over" or (self.result and self.result.get("words_public")):
            return list(team.words)
        if self.phase == "tiebreaker" and self.tiebreak and team.id in self.tiebreak["tied_team_ids"]:
            # Host can see; players only see own via my_team
            return None
        return None

    def serialize_for_host(self) -> dict[str, Any]:
        """Public dashboard state: NEVER includes secret words mid-game or team chat."""
        teams_out = []
        for t in self.teams:
            members = [
                {"id": p.id, "name": p.name, "connected": p.connected}
                for p in self.team_players(t.id)
            ]
            vote_status = []
            if self.phase in ("voting", "turn_reveal"):
                for (g_id, target_id), s in self.vote_sessions.items():
                    if g_id == t.id:
                        voters = self.eligible_voters(g_id, target_id)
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
                    "encryptor_id": t.encryptor_id,
                    "encryptor_name": self.players[t.encryptor_id].name if t.encryptor_id in self.players else None,
                    "hints_submitted": t.current_hints is not None,
                    "current_hints": self._public_hints_for(t),
                    "revealed_code": self._public_code_for(t),
                    "turn_revealed": t.turn_revealed,
                    "vote_status": vote_status,
                    "history": t.history,
                    "words": list(t.words) if self.phase in ("tiebreaker", "game_over") else None,
                }
            )

        unassigned = [
            {"id": p.id, "name": p.name, "connected": p.connected}
            for p in self.players.values()
            if p.team_id is None
        ]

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
            },
        }

    def serialize_for_player(self, player_id: str) -> dict[str, Any]:
        """Player-scoped state: ONLY includes that player's team secrets, chat & live votes."""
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
                    "players": [{"id": p.id, "name": p.name, "connected": p.connected} for p in self.team_players(t.id)],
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
                # Sealed encryptor does not vote on own team; can still intercept others
                voters = self.eligible_voters(g_id, t_id)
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

        my_submitted_hints = list(my_team.current_hints) if (my_team and my_team.current_hints and is_encryptor) else None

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
            "vote_progress": self._vote_progress_payload(),
            "tiebreak": self._tiebreak_payload(for_host=False, viewer_team_id=player.team_id),
            "result": self.result,
            "player": {
                "id": player.id,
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
                "my_code": "".join(my_team.current_code) if (is_encryptor and self.phase not in ("lobby", "game_over")) else None,
                "hints_submitted": my_team.current_hints is not None,
                "my_hints": my_submitted_hints,
                "chat": list(my_team.chat_messages),
                "turn_revealed": my_team.turn_revealed,
            }
            if my_team
            else None,
            "my_votes": my_votes,
            "teams": public_teams,
        }
