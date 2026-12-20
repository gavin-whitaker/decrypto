let ws = null;
let state = null;
let joinInfo = { join_url: "", mdns_url: "" };
let activeHistoryTeam = 0;

const HOST_LAYOUT_WIDTH = 1320;

function fitHostToScreen() {
  const zoom = Math.min(2.5, Math.max(1, window.innerWidth / HOST_LAYOUT_WIDTH));
  const container = document.querySelector(".container");
  if (container) container.style.zoom = zoom;
  document.documentElement.style.setProperty("--host-zoom", zoom);
}

window.addEventListener("resize", fitHostToScreen);
fitHostToScreen();

async function fetchInfo() {
  try {
    const res = await fetch("/api/info");
    joinInfo = await res.json();
    const primary = joinInfo.mdns_url || joinInfo.join_url;
    document.getElementById("joinUrlLine").textContent =
      `Join: ${primary}`;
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
      syncTimer();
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

function render() {
  if (!state) return;
  renderHeaderControls();
  if (state.phase === "lobby") {
    renderLobby();
  } else {
    renderDashboard();
  }
}

function phaseLabel() {
  const map = {
    giving_hints: "Writing Clues",
    voting: `Guessing ${state.active_team_name || ""}`,
    turn_reveal: `${state.active_team_name || ""} Reveal`,
    tiebreaker: "Tiebreaker",
    game_over: "Game Over",
  };
  return map[state.phase] || state.phase;
}

let timerDeadline = null;
let timerPausedRemaining = null;

function syncTimer() {
  const t = state && state.timer;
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
  return `
    <div class="ring" style="width:56px;height:56px;background:conic-gradient(var(--mag) 0 ${pct}%, #1a2036 ${pct}% 100%);box-shadow:0 0 16px rgba(255,60,172,.35)" title="${rem}s">
      <div style="width:42px;height:42px;font-size:12px">${rem}s</div>
    </div>`;
}

setInterval(() => {
  const el = document.getElementById("hostTimerRing");
  if (!el) return;
  const html = timerRingHtml();
  if (el.dataset.html !== html) {
    el.dataset.html = html;
    el.innerHTML = html;
  }
}, 250);

function renderHeaderControls() {
  const el = document.getElementById("headerControls");
  if (state.phase === "lobby") {
    el.innerHTML = "";
    return;
  }

  let timerHtml = "";
  if (state.phase === "voting" && state.timer.vote_seconds) {
    timerHtml = `
      <span id="hostTimerRing">${timerRingHtml()}</span>
      <button class="btn btn-secondary btn-sm" onclick="send({action:'toggle_pause'})" ${state.timer.paused_by_disconnect ? "disabled" : ""}>
        ${state.timer.paused ? "Resume" : "Pause"}
      </button>
    `;
  }

  let advanceBtn = "";
  if (state.phase === "giving_hints" || state.phase === "voting") {
    advanceBtn = `<button class="btn btn-secondary btn-sm" onclick="send({action:'force_reveal'})">Force Reveal</button>`;
  } else if (state.phase === "turn_reveal") {
    const nextLabel = state.has_more_teams_in_round ? "Next Team →" : "End Round →";
    advanceBtn = `<button class="btn btn-green btn-sm" onclick="send({action:'next_round'})">${nextLabel}</button>`;
  } else if (state.phase === "tiebreaker" && state.tiebreak) {
    if (state.tiebreak.all_submitted || state.tiebreak.revealed) {
      advanceBtn = `<button class="btn btn-green btn-sm" onclick="send({action:'finalize_tiebreak'})">Finalize Tiebreaker</button>`;
    } else {
      advanceBtn = `<button class="btn btn-secondary btn-sm" onclick="send({action:'force_reveal'})">Force Reveal</button>`;
    }
  }

  el.innerHTML = `
    <span class="badge badge-blue">R${state.round_num} · ${phaseLabel()}</span>
    ${timerHtml}
    ${advanceBtn}
    <button class="btn btn-red btn-sm" onclick="openResetModal()">New Game</button>
  `;
}

function renderLobby() {
  const app = document.getElementById("app");
  const totalPlayers = state.unassigned_players.length +
    state.teams.reduce((acc, t) => acc + t.players.length, 0);

  const teamNameInputs = state.teams.map((t, idx) => `
    <div style="margin-bottom:8px">
      <label class="muted">Team ${idx + 1}</label>
      <input type="text" id="teamName_${idx}" value="${escapeHtml(t.name)}" onchange="saveConfig()">
    </div>
  `).join("");

  const timerVal = state.timer.vote_seconds === null ? "0" : String(state.timer.vote_seconds);
  const clueMode = (state.lobby && state.lobby.clue_mode) || state.clue_mode || "simultaneous";
  const canStart = Boolean(state.lobby && state.lobby.can_start);
  const startErrors = (state.lobby && state.lobby.start_errors) || [];
  const teamWarnings = (state.lobby && state.lobby.team_warnings) || [];

  const unassignedHtml = state.unassigned_players.length === 0
    ? `<div class="muted" style="text-transform:none">Everyone is assigned to a team!</div>`
    : state.unassigned_players.map((p) => renderPlayerAssignRow(p, null)).join("");

  const teamsHtml = state.teams.map((t) => `
    <div class="card team-card team-accent-${t.id}">
      <div class="row between" style="margin-bottom:10px">
        <div class="row">
          <span class="team-dot"></span>
          <h3 class="card-title" style="margin:0">${escapeHtml(t.name)}</h3>
        </div>
        <span class="badge">${t.players.filter((p) => p.connected).length} online</span>
      </div>
      ${t.players.length === 0
        ? `<div class="muted" style="text-transform:none">Assign at least 2 players here</div>`
        : t.players.map((p) => renderPlayerAssignRow(p, t.id)).join("")}
    </div>
  `).join("");

  const displayUrl = (joinInfo.mdns_url || joinInfo.join_url || "").replace(/^https?:\/\//, "").replace(/\/$/, "");
  const fallbackIp = (joinInfo.join_url || "").replace(/^https?:\/\//, "").replace(/\/$/, "");

  const statusHtml = [
    ...startErrors.map((e) => `<div class="muted" style="color:var(--mag);text-transform:none;margin-top:6px">• ${escapeHtml(e)}</div>`),
    ...teamWarnings.map((w) => `<div class="muted" style="color:var(--amber);text-transform:none;margin-top:6px">⚠ ${escapeHtml(w)}</div>`),
  ].join("");

  app.innerHTML = `
    <div class="grid-2" style="margin-bottom:16px">
      <div class="join-hero">
        <div class="label-caps" style="margin-bottom:12px">Scan to join</div>
        <div class="pair-box">
          <div class="qr-box"><img src="/api/qr.svg" alt="Join QR Code"></div>
          <div class="join-link-big">${escapeHtml(displayUrl)}</div>
          ${fallbackIp && fallbackIp !== displayUrl ? `<div class="muted" style="margin-top:8px;text-transform:none;letter-spacing:0.4px">or ${escapeHtml(fallbackIp)}</div>` : ""}
          <div class="muted" style="margin-top:4px;text-transform:none;letter-spacing:0.4px">${totalPlayers} joined</div>
        </div>
      </div>

      <div class="card connect-card" style="margin-bottom:0;text-align:left">
        <div class="row between" style="margin-bottom:10px">
          <h3 class="card-title">Game Setup</h3>
        </div>
        <div class="grid-2" style="gap:10px;margin-bottom:10px">
          <div>
            <label class="muted">Vote Timer</label>
            <select id="voteSecondsSelect" onchange="saveConfig()">
              <option value="0" ${timerVal === "0" ? "selected" : ""}>Off (Consensus)</option>
              <option value="30" ${timerVal === "30" ? "selected" : ""}>30s</option>
              <option value="45" ${timerVal === "45" ? "selected" : ""}>45s</option>
              <option value="60" ${timerVal === "60" ? "selected" : ""}>60s</option>
              <option value="90" ${timerVal === "90" ? "selected" : ""}>90s</option>
              <option value="120" ${timerVal === "120" ? "selected" : ""}>120s</option>
            </select>
          </div>
          <div>
            <label class="muted">Clue Giving</label>
            <select id="clueModeSelect" onchange="saveConfig()">
              <option value="simultaneous" ${clueMode === "simultaneous" ? "selected" : ""}>Both teams at once (Official)</option>
              <option value="sequential" ${clueMode === "sequential" ? "selected" : ""}>Turn by turn (House rule)</option>
            </select>
          </div>
        </div>
        <div class="grid-2" style="gap:10px;margin-bottom:10px">
          <div>
            <label class="muted">Intercepts to Win</label>
            <select id="winIntSelect" onchange="saveConfig()">
              ${[1, 2, 3, 4, 5].map((n) => `<option value="${n}" ${state.status.win_interceptions === n ? "selected" : ""}>${n} Intercept${n > 1 ? "s" : ""}</option>`).join("")}
            </select>
          </div>
          <div>
            <label class="muted">Misses to Lose</label>
            <select id="loseMisSelect" onchange="saveConfig()">
              ${[1, 2, 3, 4, 5].map((n) => `<option value="${n}" ${state.status.lose_miscommunications === n ? "selected" : ""}>${n} Miss${n > 1 ? "es" : ""}</option>`).join("")}
            </select>
          </div>
        </div>
        <div class="grid-2" style="gap:8px">${teamNameInputs}</div>
        ${statusHtml}
        <div class="row" style="margin-top:12px">
          <button class="btn btn-secondary" onclick="send({action:'randomize_teams'})">Shuffle</button>
          <button class="btn btn-green" style="flex:1" ${canStart ? "" : "disabled"} onclick="send({action:'start_game'})">Start</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="row between" style="margin-bottom:8px">
        <h3 class="card-title">Unassigned Players</h3>
        ${state.lobby && state.lobby.disconnected_count > 0
          ? `<button class="btn btn-secondary btn-sm" onclick="send({action:'kick_disconnected'})">Remove Offline (${state.lobby.disconnected_count})</button>`
          : ""}
      </div>
      ${unassignedHtml}
    </div>

    <div class="grid-teams">${teamsHtml}</div>
  `;
}

function renderPlayerAssignRow(player, currentTeamId) {
  const pubId = escapeHtml(player.public_id);
  const buttons = state.teams.map((t, idx) => `
    <button class="btn btn-sm ${currentTeamId === t.id ? "" : "btn-secondary"}"
      onclick="send({action:'assign_team', player_id:'${pubId}', team_id:${t.id}})">
      T${idx + 1}
    </button>
  `).join("");
  return `
    <div class="player-row">
      <div class="row">
        <span class="dot ${player.connected ? "dot-on" : "dot-off"}"></span>
        <strong>${escapeHtml(player.name)}</strong>
        ${player.connected ? "" : `<span class="badge badge-amber">Offline</span>`}
      </div>
      <div class="row">
        ${buttons}
        <button class="btn btn-secondary btn-sm" title="Remove player" onclick="send({action:'kick_player', player_id:'${pubId}'})">Kick</button>
      </div>
    </div>
  `;
}

function saveConfig() {
  const voteSeconds = parseInt(document.getElementById("voteSecondsSelect").value, 10);
  const winInterceptions = parseInt(document.getElementById("winIntSelect").value, 10);
  const loseMiscommunications = parseInt(document.getElementById("loseMisSelect").value, 10);
  const clueMode = document.getElementById("clueModeSelect").value;
  const teamNames = [];
  for (let i = 0; i < 2; i++) {
    const inp = document.getElementById(`teamName_${i}`);
    teamNames.push(inp ? inp.value : `Team ${i + 1}`);
  }
  send({
    action: "configure",
    num_teams: 2,
    team_names: teamNames,
    vote_seconds: voteSeconds,
    win_interceptions: winInterceptions,
    lose_miscommunications: loseMiscommunications,
    clue_mode: clueMode,
  });
}

function renderPips(count, max, cls) {
  let html = `<span class="score-pips">`;
  for (let i = 0; i < max; i++) {
    html += `<span class="pip ${i < count ? cls : ""}"></span>`;
  }
  return html + `</span>`;
}

function renderDigitRow(digits, matches) {
  return `<div class="code-pill-row">${(digits || []).map((d, i) => {
    const cls = matches
      ? (matches[i] ? "code-digit digit-hit" : "code-digit digit-miss")
      : "code-digit";
    return `<div class="${cls}">${escapeHtml(d ?? "?")}</div>`;
  }).join("")}</div>`;
}

function renderWaitingBanner() {
  const stalled = state.waiting_for_players || [];
  if (!stalled.length || state.phase !== "voting") return "";
  const lines = stalled.map((s) => {
    const who = (s.missing_players && s.missing_players.length)
      ? s.missing_players.join(", ")
      : s.team_name;
    return `Waiting for <strong>${escapeHtml(who)}</strong> to reconnect (${escapeHtml(s.team_name)})`;
  });
  return `<div class="card" style="border-color:var(--amber);background:rgba(255,176,32,.12);text-align:center">
    <span class="badge badge-amber">Vote Paused</span>
    <div style="margin-top:6px">${lines.join(" · ")}</div>
    <div class="muted" style="margin-top:4px;text-transform:none">Kick the offline player below or click Force Reveal to continue without a miscommunication penalty.</div>
  </div>`;
}

function renderPhaseBanner() {
  const active = state.active_team || {};
  if (state.phase === "giving_hints") {
    return `<div class="card phase-banner">
      <strong>${state.clue_mode === "simultaneous" ? "Both Encryptors are writing clues..." : `${escapeHtml(active.name || "Team")}'s code giver is writing...`}</strong>
      <div class="muted" style="text-transform:none">${state.clue_mode === "simultaneous" ? "Clues stay hidden until both teams submit." : `${active.encryptor_name ? escapeHtml(active.encryptor_name) : "Encryptor"} is writing.`}</div>
    </div>`;
  }
  if (state.phase === "voting") {
    const hints = (state.teams[state.active_team_idx] && state.teams[state.active_team_idx].current_hints) || [];
    return `<div class="card transmit">
      <div class="row between" style="margin-bottom:10px">
        <span class="label-caps">${escapeHtml(active.name || "Team")}'s clues</span>
      </div>
      <div class="grid-teams" style="grid-template-columns:repeat(3,1fr);gap:12px">
        ${[0, 1, 2].map((i) => `
          <div style="border:1px solid var(--line);background:var(--inset);border-radius:8px;padding:10px 12px;font-family:var(--mono);text-align:left">
            <small style="color:var(--dim);font-size:11px;letter-spacing:2px">Clue ${i + 1}</small>
            <b style="display:block;font-size:18px;color:var(--txt);margin-top:2px;font-weight:600">${escapeHtml(hints[i] || "····")}</b>
          </div>
        `).join("")}
      </div>
    </div>`;
  }
  if (state.phase === "turn_reveal" && state.reveal) {
    const r = state.reveal;
    const ownBadge = r.own_guess
      ? (r.own_guess.no_attempt
        ? `<span class="badge badge-amber">No Attempt (Disconnected)</span>`
        : `<span class="badge ${r.own_guess.correct ? "badge-green" : "badge-amber"}">${r.own_guess.correct ? "Decrypted!" : "Miscommunication"}</span>`)
      : "";
    const own = r.own_guess
      ? `<div class="guess-block">
          <div class="row between">
            <strong>${escapeHtml(r.own_guess.guessing_team_name)} (Decrypt)</strong>
            ${ownBadge}
          </div>
          ${r.own_guess.no_attempt ? `<div class="muted" style="margin-top:4px;text-transform:none">No miscommunication token awarded.</div>` : renderDigitRow(r.own_guess.guess_digits, r.own_guess.digit_matches)}
        </div>`
      : "";
    const intercepts = (r.intercepts || []).map((g) => `
      <div class="guess-block">
        <div class="row between">
          <strong>${escapeHtml(g.guessing_team_name)} (Intercept)</strong>
          <span class="badge ${g.no_attempt ? "badge-amber" : (g.correct ? "badge-green" : "badge-red")}">${g.no_attempt ? "No Attempt" : (g.correct ? (g.practice ? "Cracked · no token (R1)" : "Intercepted!") : "Missed")}</span>
        </div>
        ${g.no_attempt ? "" : renderDigitRow(g.guess_digits, g.digit_matches)}
      </div>
    `).join("") || `<div class="muted" style="text-transform:none">No intercept attempts.</div>`;
    return `<div class="card transmit" style="border-color:rgba(182,255,60,.35);background:rgba(182,255,60,.05)">
      <div class="row between">
        <h3 class="card-title" style="margin:0">${escapeHtml(r.target_team_name)} Revealed</h3>
        <span class="badge badge-green">${(r.code || "").split("").join("-")}</span>
      </div>
      ${renderDigitRow(r.code_digits)}
      <div class="muted" style="margin:8px 0;text-transform:none">${(r.hints || []).map(escapeHtml).join(" · ")}</div>
      ${own}
      <div style="margin-top:8px">${intercepts}</div>
    </div>`;
  }
  if (state.phase === "tiebreaker") {
    return renderTiebreakPanel();
  }
  if (state.phase === "game_over") {
    return renderGameOverPanel();
  }
  return "";
}

function renderTiebreakPanel() {
  const tb = state.tiebreak;
  if (!tb) return "";
  const revealed = Boolean(tb.all_submitted || tb.revealed);
  const rows = (tb.guesses || []).map((g) => {
    if (!revealed) {
      return `
        <div class="card">
          <div class="row between">
            <strong>${escapeHtml(g.guessing_team_name)} → ${escapeHtml(g.target_team_name)}</strong>
            <span class="badge ${g.submitted ? "badge-green" : "badge-amber"}">${g.submitted ? "Submitted" : "Waiting"}</span>
          </div>
        </div>
      `;
    }
    if (!g.submitted) {
      return `<div class="card"><strong>${escapeHtml(g.guessing_team_name)}</strong> → ${escapeHtml(g.target_team_name)}: <span class="badge badge-amber">Not submitted (0/4)</span></div>`;
    }
    const slots = (g.words || []).map((w, i) => {
      const matched = g.final_matches ? g.final_matches[i] : false;
      const targetWord = (g.target_words || [])[i] || "";
      return `
        <div class="row between" style="margin-top:6px">
          <span><strong>${i + 1}.</strong> ${escapeHtml(w)} <span class="muted" style="text-transform:none">vs ${escapeHtml(targetWord)}</span></span>
          <button class="btn btn-sm ${matched ? "btn-green" : "btn-red"}"
            onclick="send({action:'set_tiebreak_override', guessing_team_id:${g.guessing_team_id}, target_team_id:${g.target_team_id}, slot:${i}, matched:${matched ? "false" : "true"}})">
            ${matched ? "Match" : "Miss"}
          </button>
        </div>
      `;
    }).join("");
    return `
      <div class="card">
        <div class="row between">
          <strong>${escapeHtml(g.guessing_team_name)} → ${escapeHtml(g.target_team_name)}</strong>
          <span class="badge badge-blue">${g.correct_count}/4</span>
        </div>
        ${slots}
      </div>
    `;
  }).join("");

  return `
    <div class="card phase-banner">
      <strong>Tiebreaker</strong>
      <div class="muted" style="text-transform:none">
        Tied: ${tb.tied_team_names.map(escapeHtml).join(", ")}.
        ${revealed ? "Review matches and click Finalize Tiebreaker." : "Real keywords stay hidden until all tied teams submit (or Force Reveal)."}
      </div>
    </div>
    ${rows}
  `;
}

function renderGameOverPanel() {
  const result = state.result || {};
  let headline = "Game Over";
  if (result.draw) headline = "Draw!";
  else if ((result.winners || []).length) headline = `Winner: ${result.winners.join(", ")}`;
  const scores = (result.scores || []).map((s) => `
    <div class="row between" style="margin-top:6px">
      <span>${escapeHtml(s.team_name)}</span>
      <span class="muted" style="text-transform:none">${s.interceptions} intercepts · ${s.miscommunications} misses · score ${s.score}</span>
    </div>
  `).join("");
  const words = state.teams.map((t) => `
    <div class="card team-card team-accent-${t.id}">
      <strong>${escapeHtml(t.name)}</strong>
      <div class="grid-4" style="margin-top:8px">
        ${(t.words || []).map((w, i) => `
          <div class="word-box">
            <div class="word-num">${i + 1}</div>
            <div class="word-text">${escapeHtml(w)}</div>
          </div>
        `).join("")}
      </div>
    </div>
  `).join("");
  return `
    <div class="card" style="border-color:var(--green);text-align:center">
      <h2 style="margin:0 0 8px">${escapeHtml(headline)}</h2>
      <div class="muted">${escapeHtml(result.reason || "")}</div>
      ${scores}
    </div>
    <div class="grid-teams">${words}</div>
  `;
}

function renderDashboard() {
  const app = document.getElementById("app");
  const winTarget = state.status.win_interceptions || 2;
  const loseTarget = state.status.lose_miscommunications || 2;
  const betweenRounds = state.phase === "turn_reveal" || state.phase === "game_over" || state.phase === "tiebreaker";

  const teamCards = state.teams.map((t) => {
    const isActiveTurn = (state.phase === "voting" || state.phase === "turn_reveal" || (state.phase === "giving_hints" && state.clue_mode === "sequential")) && t.id === state.active_team_idx;
    let hintsBlock = "";
    if (state.phase === "giving_hints") {
      if (state.clue_mode === "sequential" && t.id !== state.active_team_idx) {
        hintsBlock = `<div class="muted" style="margin-top:10px;text-transform:none">Waiting for their turn...</div>`;
      } else {
        hintsBlock = t.hints_submitted
          ? `<div style="margin-top:10px"><span class="badge badge-green">Clues Ready (Hidden)</span></div>`
          : `<div class="muted" style="margin-top:10px;text-transform:none">Encryptor <strong>${escapeHtml(t.encryptor_name || "?")}</strong> is writing clues...</div>`;
      }
    } else if (t.current_hints) {
      hintsBlock = `<div style="margin-top:10px">${t.current_hints.map((h) => `<span class="chip">${escapeHtml(h)}</span>`).join("")}</div>`;
    } else if (t.turn_revealed) {
      hintsBlock = "";
    } else {
      hintsBlock = `<div class="muted" style="margin-top:10px;text-transform:none">Waiting for their turn this round...</div>`;
    }

    const codeBlock = t.revealed_code
      ? `<div style="margin-top:8px"><span class="badge badge-green">Code: ${t.revealed_code.split("").join(" - ")}</span></div>`
      : "";

    const voteBlock = (t.vote_status || []).map((v) => `
      <div class="muted" style="margin-top:5px;text-transform:none">
        Guessing ${escapeHtml(v.target_team_name)}:
        ${v.locked
          ? `<span class="badge badge-green">Locked</span>`
          : `<span class="badge badge-amber">${v.agreed_count}/${v.required_count} agreed</span>`}
      </div>
    `).join("");

    const canSetEncryptor = state.phase === "giving_hints" && !t.hints_submitted;
    const rosterBlock = (t.players || []).map((p) => {
      const canKick = betweenRounds || !p.connected;
      const encryptorCtl = p.is_encryptor
        ? `<span class="badge badge-blue" style="padding:2px 8px;font-size:10px">Code giver</span>`
        : (canSetEncryptor
          ? `<button class="btn btn-secondary btn-sm" style="min-height:28px;padding:4px 10px;font-size:11px" onclick="send({action:'set_encryptor', player_id:'${escapeHtml(p.public_id)}'})">Make code giver</button>`
          : "");
      return `
        <div class="row between" style="margin-top:6px;font-family:var(--mono);font-size:12px">
          <div class="row">
            <span class="dot ${p.connected ? "dot-on" : "dot-off"}"></span>
            <span>${escapeHtml(p.name)}</span>
            ${p.connected ? "" : `<span class="badge badge-amber" style="padding:2px 8px;font-size:10px">Offline</span>`}
          </div>
          <div class="row">
          ${encryptorCtl}
          ${canKick ? `<button class="btn btn-secondary btn-sm" style="min-height:28px;padding:4px 10px;font-size:11px" onclick="send({action:'kick_player', player_id:'${escapeHtml(p.public_id)}'})">Kick</button>` : ""}
          </div>
        </div>
      `;
    }).join("");

    return `
      <div class="card team-card team-accent-${t.id}" style="margin-bottom:0;${isActiveTurn ? "box-shadow:0 0 0 2px var(--accent), 0 10px 30px rgba(0,0,0,0.35)" : ""}">
        <div class="row between">
          <div class="row">
            <span class="team-dot"></span>
            <h3 class="card-title" style="margin:0">${escapeHtml(t.name)}</h3>
          </div>
          ${isActiveTurn ? `<span class="badge badge-blue">Active Turn</span>` : ""}
        </div>
        <div class="row between" style="margin-top:8px">
          <span class="muted">Intercepts (${t.interceptions}/${winTarget}) ${renderPips(t.interceptions, winTarget, "pip-win")}</span>
          <span class="muted">Misses (${t.miscommunications}/${loseTarget}) ${renderPips(t.miscommunications, loseTarget, "pip-miss")}</span>
        </div>
        ${hintsBlock}
        ${codeBlock}
        ${voteBlock}
        <div style="margin-top:10px;border-top:1px solid var(--line);padding-top:8px">${rosterBlock}</div>
      </div>
    `;
  }).join("");

  if (activeHistoryTeam >= state.teams.length) activeHistoryTeam = 0;
  const selTeam = state.teams[activeHistoryTeam];
  const tabs = state.teams.map((t, idx) => `
    <button class="tab-btn ${idx === activeHistoryTeam ? "active" : ""}"
      onclick="activeHistoryTeam=${idx};renderDashboard()">
      ${escapeHtml(t.name)}
    </button>
  `).join("");

  const numberBoard = [1, 2, 3, 4].map((n) => {
    const chips = [];
    selTeam.history.forEach((r) => {
      r.code.split("").forEach((d, i) => {
        if (d === String(n) && r.hints[i]) chips.push(r.hints[i]);
      });
    });
    return `
      <div class="word-box team-accent-${selTeam.id}">
        <div class="word-num">#${n}</div>
        <div style="margin-top:6px">
          ${chips.length ? chips.map((c) => `<span class="chip">${escapeHtml(c)}</span>`).join("") : `<span class="muted">—</span>`}
        </div>
      </div>
    `;
  }).join("");

  const historyList = selTeam.history.length === 0
    ? `<div class="muted" style="text-transform:none">No completed turns yet.</div>`
    : selTeam.history.slice().reverse().map((r) => {
      const guesses = (r.guesses || []).map((g) => `
        <span class="badge ${g.no_attempt ? "badge-amber" : (g.correct ? "badge-green" : "badge-red")}" style="margin-left:4px">
          ${escapeHtml(g.guessing_team_name)} ${g.no_attempt ? "no attempt" : `${escapeHtml(g.guess)} ${g.correct ? "✓" : "✗"}`}
        </span>
      `).join("");
      return `
        <div class="history-item">
          <span class="badge badge-blue">R${r.round}</span>
          <span class="badge badge-green">${r.code.split("").join("-")}</span>
          <span style="margin-left:8px">${r.hints.map(escapeHtml).join(" · ")}</span>
          <div style="margin-top:6px">${guesses}</div>
        </div>
      `;
    }).join("");

  const showBoard = state.phase !== "game_over" && state.phase !== "tiebreaker";

  app.innerHTML = `
    ${renderWaitingBanner()}
    ${renderPhaseBanner()}
    ${state.phase === "game_over" ? "" : `<div class="grid-teams" style="margin-bottom:16px">${teamCards}</div>`}
    ${showBoard ? `
      <div class="card">
        <div class="row between" style="margin-bottom:12px">
          <h3 class="card-title" style="margin:0">Clue Board</h3>
          <div class="tabs">${tabs}</div>
        </div>
        <div class="grid-4" style="margin-bottom:14px">${numberBoard}</div>
        ${historyList}
      </div>
    ` : ""}
  `;
}

fetchInfo();
connectWS();
