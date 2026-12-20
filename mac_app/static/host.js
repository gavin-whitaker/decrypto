let ws = null;
let state = null;
let joinInfo = { join_url: "", mdns_url: "" };

const STAGE_WIDTH = 1600;
const STAGE_HEIGHT = 900;
const MAX_ROUNDS = 8;

function fitStageToScreen() {
  const zoom = Math.min(window.innerWidth / STAGE_WIDTH, window.innerHeight / STAGE_HEIGHT);
  document.getElementById("tvStage").style.zoom = zoom;
}

window.addEventListener("resize", fitStageToScreen);
fitStageToScreen();

async function fetchInfo() {
  try {
    const res = await fetch("/api/info");
    joinInfo = await res.json();
    const primary = joinInfo.mdns_url || joinInfo.join_url;
    document.getElementById("joinUrlLine").textContent = `Join: ${primary}`;
    render();
  } catch (e) {
    document.getElementById("joinUrlLine").textContent = "Server running on port 8765";
  }
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws/host`);
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "error") {
      showError(msg.message);
      return;
    }
    if (msg.type === "state") {
      hideError();
      state = msg.data;
      syncTimers();
      render();
    }
  };
  ws.onclose = () => setTimeout(connectWS, 1500);
}

function send(payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  }
}

function openResetModal() {
  document.getElementById("confirmModal").style.display = "flex";
}

function closeResetModal() {
  document.getElementById("confirmModal").style.display = "none";
}

function confirmResetGame() {
  closeResetModal();
  send({ action: "reset_to_lobby" });
}

function showError(msg) {
  const box = document.getElementById("errorBox");
  box.textContent = msg;
  box.style.display = "block";
  clearTimeout(showError.timer);
  showError.timer = setTimeout(hideError, 5000);
}

function hideError() {
  document.getElementById("errorBox").style.display = "none";
}

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function teamColor(id) {
  return `var(--team-${id})`;
}

function render() {
  if (!state) return;
  renderHeader();
  if (state.phase === "lobby") renderLobby();
  else if (state.phase === "game_over") renderGameOver();
  else renderGame();
}

// ---------- timers (counted down locally; the server only pushes changes) ----------

let timerDeadline = null;
let timerPausedRemaining = null;
let autoAdvanceDeadline = null;

function syncTimers() {
  const t = state && state.timer;
  autoAdvanceDeadline = t && t.auto_advance_in != null ? Date.now() + t.auto_advance_in * 1000 : null;
  if (!t || state.phase !== "voting" || !t.vote_seconds || t.remaining_seconds == null) {
    timerDeadline = null;
    timerPausedRemaining = null;
  } else if (t.paused) {
    timerDeadline = null;
    timerPausedRemaining = t.remaining_seconds;
  } else {
    timerPausedRemaining = null;
    timerDeadline = Date.now() + t.remaining_seconds * 1000;
  }
}

function timerRemaining() {
  if (timerPausedRemaining != null) return timerPausedRemaining;
  if (timerDeadline == null) return null;
  return Math.max(0, Math.ceil((timerDeadline - Date.now()) / 1000));
}

function timerRingHtml() {
  const rem = timerRemaining();
  if (rem == null) return "";
  const total = (state && state.timer.vote_seconds) || 1;
  const pct = Math.max(0, Math.min(100, Math.round((rem / total) * 100)));
  const color = rem <= 10 ? "var(--mag)" : "var(--cyan)";
  return `
    <div class="ring tv-ring" style="background:conic-gradient(${color} 0 ${pct}%, #1a2036 ${pct}% 100%)">
      <div>${rem}${timerPausedRemaining != null ? "⏸" : ""}</div>
    </div>`;
}

function autoAdvanceText() {
  if (autoAdvanceDeadline == null) return "";
  const secs = Math.max(0, Math.ceil((autoAdvanceDeadline - Date.now()) / 1000));
  if (state.phase === "tiebreaker") return `Final result in ${secs}s`;
  if (state.phase === "round_standings") return `Round ${state.round_num + 1} starts in ${secs}s`;
  return `${state.has_more_teams_in_round ? "Next team" : "Continuing"} in ${secs}s`;
}

function refreshLive(id, html) {
  const el = document.getElementById(id);
  if (el && el.dataset.html !== html) {
    el.dataset.html = html;
    el.innerHTML = html;
  }
}

setInterval(() => {
  refreshLive("hostTimerRing", timerRingHtml());
  refreshLive("tvAutoAdvance", escapeHtml(autoAdvanceText()));
}, 250);

// ---------- header ----------

function phaseLabel() {
  const active = escapeHtml(state.active_team_name || "");
  const map = {
    giving_hints: state.clue_mode === "sequential" ? `${active} writing clues` : "Writing clues",
    voting: `Guessing ${active}'s code`,
    turn_reveal: `${active}'s code revealed`,
    round_standings: "Standings",
    tiebreaker: "Tiebreaker",
    game_over: "Game over",
  };
  return map[state.phase] || "";
}

function renderHeader() {
  const phaseEl = document.getElementById("tvPhase");
  const el = document.getElementById("headerControls");
  if (state.phase === "lobby") {
    phaseEl.innerHTML = "";
    el.innerHTML = "";
    return;
  }
  phaseEl.innerHTML = state.phase === "game_over"
    ? "Game over"
    : `<b>Round ${state.round_num}</b><span> / ${MAX_ROUNDS}</span> · ${phaseLabel()}`;

  const controls = [];
  if (state.phase === "voting" && state.timer.vote_seconds) {
    controls.push(`<span id="hostTimerRing">${timerRingHtml()}</span>`);
    controls.push(`<button class="btn btn-secondary btn-sm" onclick="send({action:'toggle_pause'})" ${state.timer.paused_by_disconnect ? "disabled" : ""}>${state.timer.paused ? "Resume" : "Pause"}</button>`);
  }
  if (state.phase === "giving_hints" || state.phase === "voting") {
    controls.push(`<button class="btn btn-secondary btn-sm" onclick="send({action:'force_reveal'})">Force Reveal</button>`);
  } else if (state.phase === "tiebreaker" && state.tiebreak && !(state.tiebreak.all_submitted || state.tiebreak.revealed)) {
    controls.push(`<button class="btn btn-secondary btn-sm" onclick="send({action:'force_reveal'})">Force Reveal</button>`);
  }
  if (state.phase !== "game_over") {
    controls.push(`<button class="btn btn-secondary btn-sm" onclick="openResetModal()">New Game</button>`);
  }
  el.innerHTML = controls.join("");
}

// ---------- lobby ----------

function renderLobby() {
  const totalPlayers = state.unassigned_players.length +
    state.teams.reduce((acc, t) => acc + t.players.length, 0);
  const timerVal = state.timer.vote_seconds === null ? "0" : String(state.timer.vote_seconds);
  const clueMode = (state.lobby && state.lobby.clue_mode) || state.clue_mode || "simultaneous";
  const canStart = Boolean(state.lobby && state.lobby.can_start);
  const startErrors = (state.lobby && state.lobby.start_errors) || [];
  const teamWarnings = (state.lobby && state.lobby.team_warnings) || [];
  const displayUrl = (joinInfo.mdns_url || joinInfo.join_url || "").replace(/^https?:\/\//, "").replace(/\/$/, "");
  const fallbackIp = (joinInfo.join_url || "").replace(/^https?:\/\//, "").replace(/\/$/, "");

  const statusHtml = [
    ...startErrors.map((e) => `<div class="tv-note bad">${escapeHtml(e)}</div>`),
    ...teamWarnings.map((w) => `<div class="tv-note warn">${escapeHtml(w)}</div>`),
  ].join("");

  const column = (title, color, players, teamId, extra = "") => `
    <div class="tv-panel tv-lobby-col" style="--team-color:${color}">
      <div class="tv-lobby-col-head">
        <span>${escapeHtml(title)}</span>
        ${extra}
      </div>
      <div class="tv-list">
        ${players.length
          ? players.map((p) => renderPlayerAssignRow(p, teamId)).join("")
          : `<div class="tv-empty">${teamId === null ? "Everyone is on a team" : "Needs at least 2 players"}</div>`}
      </div>
    </div>`;

  const offlineBtn = state.lobby && state.lobby.disconnected_count > 0
    ? `<button class="btn btn-secondary btn-sm" onclick="send({action:'kick_disconnected'})">Remove offline (${state.lobby.disconnected_count})</button>`
    : "";

  document.getElementById("app").innerHTML = `
    <div class="tv-lobby">
      <div class="tv-panel tv-join">
        <div class="tv-label">Scan to join</div>
        <div class="tv-qr"><img src="/api/qr.svg" alt="Join QR Code"></div>
        <div class="tv-url">${escapeHtml(displayUrl)}</div>
        ${fallbackIp && fallbackIp !== displayUrl ? `<div class="tv-sub">or ${escapeHtml(fallbackIp)}</div>` : ""}
        <div class="tv-joined">${totalPlayers} joined</div>
      </div>
      <div class="tv-lobby-right">
        <div class="tv-panel">
          <div class="tv-setup-grid">
            <label>Vote timer
              <select id="voteSecondsSelect" onchange="saveConfig()">
                ${[["0", "Off"], ["30", "30s"], ["45", "45s"], ["60", "60s"], ["90", "90s"], ["120", "120s"]]
                  .map(([v, l]) => `<option value="${v}" ${timerVal === v ? "selected" : ""}>${l}</option>`).join("")}
              </select>
            </label>
            <label>Clue giving
              <select id="clueModeSelect" onchange="saveConfig()">
                <option value="simultaneous" ${clueMode === "simultaneous" ? "selected" : ""}>Both teams at once (Official)</option>
                <option value="sequential" ${clueMode === "sequential" ? "selected" : ""}>Turn by turn (House rule)</option>
              </select>
            </label>
            <label>Intercepts to win
              <select id="winIntSelect" onchange="saveConfig()">
                ${[1, 2, 3, 4, 5].map((n) => `<option value="${n}" ${state.status.win_interceptions === n ? "selected" : ""}>${n}</option>`).join("")}
              </select>
            </label>
            <label>Misses to lose
              <select id="loseMisSelect" onchange="saveConfig()">
                ${[1, 2, 3, 4, 5].map((n) => `<option value="${n}" ${state.status.lose_miscommunications === n ? "selected" : ""}>${n}</option>`).join("")}
              </select>
            </label>
            ${state.teams.map((t, idx) => `
              <label>Team ${idx + 1} name
                <input type="text" id="teamName_${idx}" value="${escapeHtml(t.name)}" onchange="saveConfig()">
              </label>`).join("")}
          </div>
          <div class="tv-start-row">
            <div class="tv-start-notes">${statusHtml}</div>
            <button class="btn btn-secondary" onclick="send({action:'randomize_teams'})">Shuffle</button>
            <button class="btn btn-green tv-start" ${canStart ? "" : "disabled"} onclick="send({action:'start_game'})">Start Game</button>
          </div>
        </div>
        <div class="tv-lobby-teams">
          ${column("Unassigned", "var(--line-strong)", state.unassigned_players, null, offlineBtn)}
          ${state.teams.map((t) => column(t.name, teamColor(t.id), t.players, t.id)).join("")}
        </div>
      </div>
    </div>
  `;
}

function renderPlayerAssignRow(player, currentTeamId) {
  const pubId = escapeHtml(player.public_id);
  const buttons = state.teams.map((t, idx) => `
    <button class="tv-mini ${currentTeamId === t.id ? "on" : ""}"
      onclick="send({action:'assign_team', player_id:'${pubId}', team_id:${t.id}})">T${idx + 1}</button>
  `).join("");
  return `
    <div class="tv-lobby-row ${player.connected ? "" : "off"}">
      <span><span class="dot ${player.connected ? "dot-on" : "dot-off"}"></span> ${escapeHtml(player.name)}</span>
      <span class="tv-row-btns">
        ${buttons}
        <button class="tv-mini" title="Remove player" onclick="send({action:'kick_player', player_id:'${pubId}'})">✕</button>
      </span>
    </div>
  `;
}

function saveConfig() {
  const teamNames = [];
  for (let i = 0; i < 2; i++) {
    const inp = document.getElementById(`teamName_${i}`);
    teamNames.push(inp ? inp.value : `Team ${i + 1}`);
  }
  send({
    action: "configure",
    num_teams: 2,
    team_names: teamNames,
    vote_seconds: parseInt(document.getElementById("voteSecondsSelect").value, 10),
    win_interceptions: parseInt(document.getElementById("winIntSelect").value, 10),
    lose_miscommunications: parseInt(document.getElementById("loseMisSelect").value, 10),
    clue_mode: document.getElementById("clueModeSelect").value,
  });
}

// ---------- in-game ----------

function pips(count, max, cls) {
  let html = `<span class="tv-pips">`;
  for (let i = 0; i < max; i++) html += `<span class="tv-pip ${i < count ? cls : ""}"></span>`;
  return html + `</span>`;
}

function guessDigits(digits, matches) {
  return `<span class="tv-gdigits">${(digits || []).map((d, i) => {
    const cls = matches ? (matches[i] ? "hit" : "miss") : "";
    return `<span class="tv-gd ${cls}">${escapeHtml(d ?? "?")}</span>`;
  }).join("")}</span>`;
}

function renderStage() {
  const active = state.active_team || {};
  const stalled = (state.waiting_for_players || []).filter(() => state.phase === "voting");
  const pausedNote = stalled.length
    ? `<div class="tv-note warn">Paused: waiting for ${stalled.map((s) => escapeHtml((s.missing_players || []).join(", ") || s.team_name)).join(", ")} to reconnect</div>`
    : "";

  if (state.phase === "giving_hints") {
    const writers = state.teams
      .filter((t) => state.clue_mode !== "sequential" || t.id === state.active_team_idx)
      .map((t) => `
        <span class="tv-pill ${t.hints_submitted ? "ok" : "wait"}" style="--team-color:${teamColor(t.id)}">
          <i></i>${escapeHtml(t.name)} · ${t.hints_submitted ? "Clues ready" : `${escapeHtml(t.encryptor_name || "Code giver")} is writing…`}
        </span>`).join("");
    return `
      <div class="tv-panel tv-stage-panel tv-center">
        <div class="tv-big">Round ${state.round_num}</div>
        <div class="tv-sub">${state.clue_mode === "sequential" ? `${escapeHtml(active.name || "")}'s code giver is writing clues` : "Code givers are writing their clues"}</div>
        <div class="tv-status-row">${writers}</div>
      </div>`;
  }

  if (state.phase === "voting") {
    const target = state.teams[state.active_team_idx] || {};
    const hints = target.current_hints || [];
    const status = state.teams.map((t) => {
      const v = (t.vote_status || []).find((x) => x.target_team_id === state.active_team_idx);
      if (!v) return "";
      const label = t.id === state.active_team_idx ? `${escapeHtml(t.name)} decoding` : `${escapeHtml(t.name)} intercepting`;
      return `<span class="tv-pill ${v.locked ? "ok" : "wait"}" style="--team-color:${teamColor(t.id)}"><i></i>${label} · ${v.locked ? "Locked in" : `${v.agreed_count}/${v.required_count} agreed`}</span>`;
    }).join("");
    return `
      <div class="tv-panel tv-stage-panel" style="--team-color:${teamColor(state.active_team_idx)}">
        <div class="tv-label">${escapeHtml(target.name || "")}'s clues</div>
        <div class="tv-clues">
          ${[0, 1, 2].map((i) => `<div class="tv-clue"><small>Clue ${i + 1}</small><b>${escapeHtml(hints[i] || "····")}</b></div>`).join("")}
        </div>
        ${pausedNote}
        <div class="tv-status-row">${status}</div>
      </div>`;
  }

  if (state.phase === "turn_reveal" && state.reveal) {
    const r = state.reveal;
    const rows = [r.own_guess, ...(r.intercepts || [])].filter(Boolean).map((g) => {
      let verdict;
      let tone;
      if (g.no_attempt) {
        verdict = "No attempt";
        tone = "neutral";
      } else if (g.is_own_team) {
        verdict = g.correct ? "Decoded" : "Miscommunication";
        tone = g.correct ? "good" : "bad";
      } else if (g.practice) {
        verdict = g.correct ? "Correct · no point in round 1" : "Missed";
        tone = "neutral";
      } else {
        verdict = g.correct ? "Intercepted!" : "Missed";
        tone = g.correct ? "good" : "neutral";
      }
      return `
        <div class="tv-guess" style="--team-color:${teamColor(g.guessing_team_id)}">
          <span class="tv-guess-name"><i></i>${escapeHtml(g.guessing_team_name)}</span>
          ${g.no_attempt ? "" : guessDigits(g.guess_digits, g.digit_matches)}
          <span class="tv-verdict ${tone}">${verdict}</span>
        </div>`;
    }).join("");
    const digits = r.code_digits || [];
    return `
      <div class="tv-panel tv-stage-panel" style="--team-color:${teamColor(r.target_team_id)}">
        <div class="tv-reveal">
          <div>
            <div class="tv-label">${escapeHtml(r.target_team_name)}'s code</div>
            <div class="tv-code">
              ${digits.map((d, i) => `<div class="tv-code-cell"><div class="tv-digit">${escapeHtml(d)}</div><small>${escapeHtml((r.hints || [])[i] || "")}</small></div>`).join("")}
            </div>
          </div>
          <div class="tv-guesses">${rows}</div>
        </div>
        <div class="tv-countdown" id="tvAutoAdvance">${escapeHtml(autoAdvanceText())}</div>
      </div>`;
  }

  if (state.phase === "round_standings") {
    const winTarget = state.status.win_interceptions || 2;
    const loseTarget = state.status.lose_miscommunications || 2;
    const rows = state.teams.map((t) => `
      <div class="tv-standing" style="--team-color:${teamColor(t.id)}">
        <span class="tv-guess-name"><i></i>${escapeHtml(t.name)}</span>
        <span>Intercepts <b>${t.interceptions}/${winTarget}</b></span>
        <span>Misses <b>${t.miscommunications}/${loseTarget}</b></span>
      </div>`).join("");
    return `
      <div class="tv-panel tv-stage-panel tv-center">
        <div class="tv-big">After round ${state.round_num}</div>
        <div class="tv-standings">${rows}</div>
        <div class="tv-countdown" id="tvAutoAdvance">${escapeHtml(autoAdvanceText())}</div>
      </div>`;
  }

  if (state.phase === "tiebreaker" && state.tiebreak) {
    const tb = state.tiebreak;
    const revealed = Boolean(tb.all_submitted || tb.revealed);
    const rows = (tb.guesses || []).map((g) => {
      if (!revealed) {
        return `<span class="tv-pill ${g.submitted ? "ok" : "wait"}" style="--team-color:${teamColor(g.guessing_team_id)}"><i></i>${escapeHtml(g.guessing_team_name)} · ${g.submitted ? "Guess submitted" : "Guessing…"}</span>`;
      }
      const words = (g.words || []).map((w, i) => {
        const hit = g.final_matches ? g.final_matches[i] : false;
        return `<span class="tv-tb-word ${hit ? "hit" : "miss"}" title="Click to flip" onclick="send({action:'set_tiebreak_override', guessing_team_id:${g.guessing_team_id}, target_team_id:${g.target_team_id}, slot:${i}, matched:${hit ? "false" : "true"}})">
          ${escapeHtml(w || "—")}<small>${escapeHtml((g.target_words || [])[i] || "")}</small></span>`;
      }).join("");
      return `
        <div class="tv-guess" style="--team-color:${teamColor(g.guessing_team_id)}">
          <span class="tv-guess-name"><i></i>${escapeHtml(g.guessing_team_name)}</span>
          <span class="tv-tb-words">${words}</span>
          <span class="tv-verdict ${g.correct_count ? "good" : "neutral"}">${g.correct_count}/4</span>
        </div>`;
    }).join("");
    return `
      <div class="tv-panel tv-stage-panel">
        <div class="tv-label">Tiebreaker</div>
        <div class="tv-sub" style="margin-bottom:16px">${revealed
          ? "Each team guessed the other team's keywords."
          : `${tb.tied_team_names.map(escapeHtml).join(" and ")} are tied. Guess the other team's 4 keywords on your phones.`}</div>
        <div class="${revealed ? "tv-guesses" : "tv-status-row"}">${rows}</div>
        ${revealed ? `<div class="tv-countdown" id="tvAutoAdvance">${escapeHtml(autoAdvanceText())}</div>` : ""}
      </div>`;
  }
  return "";
}

function renderTeamPanel(t) {
  const winTarget = state.status.win_interceptions || 2;
  const loseTarget = state.status.lose_miscommunications || 2;
  const canSetEncryptor = state.phase === "giving_hints" && !t.hints_submitted;
  const betweenTurns = ["turn_reveal", "round_standings", "tiebreaker"].includes(state.phase);

  const roster = (t.players || []).map((p) => {
    const pid = escapeHtml(p.public_id);
    const actions = [];
    if (!p.is_encryptor && canSetEncryptor) {
      actions.push(`<button class="tv-mini" title="Make code giver" onclick="send({action:'set_encryptor', player_id:'${pid}'})">Make code giver</button>`);
    }
    if (betweenTurns || !p.connected) {
      actions.push(`<button class="tv-mini" title="Remove player" onclick="send({action:'kick_player', player_id:'${pid}'})">✕</button>`);
    }
    return `
      <span class="tv-player ${p.connected ? "" : "off"} ${p.is_encryptor ? "enc" : ""}">
        <span class="dot ${p.connected ? "dot-on" : "dot-off"}"></span>${escapeHtml(p.name)}${p.is_encryptor ? `<em>code giver</em>` : ""}${actions.join("")}
      </span>`;
  }).join("");

  const board = [1, 2, 3, 4].map((n) => {
    const clues = [];
    (t.history || []).forEach((r) => {
      r.code.split("").forEach((d, i) => {
        if (d === String(n) && r.hints[i]) clues.push(r.hints[i]);
      });
    });
    return `
      <div class="tv-col">
        <div class="tv-col-num">${n}</div>
        ${clues.map((c) => `<div class="tv-clue-chip">${escapeHtml(c)}</div>`).join("")}
      </div>`;
  }).join("");

  const isActive = ["voting", "turn_reveal"].includes(state.phase) && t.id === state.active_team_idx;
  return `
    <div class="tv-panel tv-team ${isActive ? "active" : ""}" style="--team-color:${teamColor(t.id)}">
      <div class="tv-team-head">
        <span class="tv-team-name"><i></i>${escapeHtml(t.name)}</span>
        <span class="tv-score">
          <span>Intercepts ${pips(t.interceptions, winTarget, "win")}</span>
          <span>Misses ${pips(t.miscommunications, loseTarget, "miss")}</span>
        </span>
      </div>
      <div class="tv-roster">${roster}</div>
      <div class="tv-board">${board}</div>
    </div>`;
}

function renderGame() {
  document.getElementById("app").innerHTML = `
    ${renderStage()}
    <div class="tv-teams">${state.teams.map(renderTeamPanel).join("")}</div>
  `;
}

function renderGameOver() {
  const result = state.result || {};
  let headline = "Game over";
  if (result.draw) headline = "It's a draw";
  else if ((result.winners || []).length) headline = `${result.winners.join(" & ")} win!`;
  const reasons = {
    threshold_win: "Reached the interception target",
    threshold_loss: "The other team hit the miscommunication limit",
    round_cap: `Highest score after ${MAX_ROUNDS} rounds`,
    score_tiebreak: "Higher score at the end of the round",
    tiebreaker: "Won the tiebreaker",
    tiebreaker_draw: "The tiebreaker ended level",
  };
  const tbScores = {};
  (result.tiebreak_scores || []).forEach((s) => { tbScores[s.team_id] = s.correct; });
  const teams = state.teams.map((t) => {
    const s = (result.scores || []).find((x) => x.team_id === t.id) || {};
    const won = (result.winner_ids || []).includes(t.id);
    return `
      <div class="tv-panel tv-final ${won ? "won" : ""}" style="--team-color:${teamColor(t.id)}">
        <div class="tv-team-head">
          <span class="tv-team-name"><i></i>${escapeHtml(t.name)}</span>
          <span class="tv-score">
            <span>Intercepts ${s.interceptions ?? t.interceptions}</span>
            <span>Misses ${s.miscommunications ?? t.miscommunications}</span>
            ${t.id in tbScores ? `<span>Tiebreak ${tbScores[t.id]}/4</span>` : ""}
          </span>
        </div>
        <div class="tv-words">
          ${(t.words || []).map((w, i) => `<div class="tv-word"><small>${i + 1}</small>${escapeHtml(w)}</div>`).join("")}
        </div>
      </div>`;
  }).join("");
  document.getElementById("app").innerHTML = `
    <div class="tv-panel tv-stage-panel tv-center">
      <div class="tv-big">${escapeHtml(headline)}</div>
      <div class="tv-sub">${escapeHtml(reasons[result.reason] || "")}</div>
      <div style="margin-top:22px"><button class="btn btn-green" onclick="send({action:'reset_to_lobby'})">Back to Lobby</button></div>
    </div>
    <div class="tv-teams">${teams}</div>
  `;
}

fetchInfo();
connectWS();
