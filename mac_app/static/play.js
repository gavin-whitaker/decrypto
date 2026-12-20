let ws = null;
let state = null;
let playerId = localStorage.getItem("decrypto_player_id") || "";
let playerToken = localStorage.getItem("decrypto_player_token") || "";
let playerName = localStorage.getItem("decrypto_player_name") || "";
let activeHistoryTeam = 0;
let activeNotesTab = "team";
let draftHints = ["", "", ""];
let lastHintRound = -1;
let notesDebounce = null;
let tiebreakDrafts = {};

const MAX_CLUE_LENGTH = 40;

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function normWord(s) {
  return String(s ?? "").trim().toLowerCase().replace(/\s+/g, " ");
}

function clearCredentials() {
  localStorage.removeItem("decrypto_player_id");
  localStorage.removeItem("decrypto_player_token");
  playerId = "";
  playerToken = "";
}

function showError(msg) {
  const box = document.getElementById("errorBox");
  box.textContent = msg;
  box.style.display = "block";
}

function hideError() {
  document.getElementById("errorBox").style.display = "none";
}

async function joinGame(name) {
  hideError();
  const res = await fetch("/api/join", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name,
      player_id: playerId || null,
      token: playerToken || null,
    }),
  });
  const data = await res.json();
  if (!res.ok) {
    showError(data.detail || "Could not join game.");
    return;
  }
  playerId = data.player_id;
  playerToken = data.token;
  playerName = name;
  localStorage.setItem("decrypto_player_id", playerId);
  localStorage.setItem("decrypto_player_token", playerToken);
  localStorage.setItem("decrypto_player_name", playerName);
  state = data.state;
  syncTimer();
  connectWS();
  render();
}

function connectWS() {
  if (!playerId || !playerToken) return;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(
    `${proto}//${location.host}/ws/player/${encodeURIComponent(playerId)}?token=${encodeURIComponent(playerToken)}`
  );
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "error") {
      showError(msg.message);
      return;
    }
    if (msg.type === "state") {
      hideError();
      state = msg.data;
      if (!state.registered) {
        clearCredentials();
        ws.close();
        renderJoin();
        return;
      }
      syncTimer();
      render();
    }
  };
  ws.onclose = (ev) => {
    if (ev.code === 1008 || ev.code === 4404) {
      clearCredentials();
      state = null;
      renderJoin();
      return;
    }
    if (playerId && playerToken) setTimeout(connectWS, 1500);
  };
}

function send(payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  }
}

function renderJoin() {
  document.getElementById("app").innerHTML = `
    <div class="card connect-card" style="margin-top:28px;text-align:center">
      <h1 class="title" style="margin-bottom:6px;font-size:clamp(26px,7vw,34px);letter-spacing:1px">Decrypto</h1>
      <p class="muted" style="margin-top:0;text-transform:none;letter-spacing:0.4px">Enter your name to join.</p>
      <input class="fld" type="text" id="joinNameInput" placeholder="Your name" maxlength="24" value="${escapeHtml(playerName)}" style="margin-bottom:12px;text-align:center">
      <button class="btn btn-block" onclick="submitJoin()">Join</button>
    </div>
  `;
  document.getElementById("joinNameInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitJoin();
  });
}

function submitJoin() {
  const val = (document.getElementById("joinNameInput").value || "").trim();
  if (!val) {
    showError("Please enter your name.");
    return;
  }
  joinGame(val);
}

function render() {
  if (!playerId || !playerToken || !state || !state.registered) {
    renderJoin();
    return;
  }
  if (state.phase === "lobby") {
    renderLobby();
    return;
  }
  renderGame();
}

function renderLobby() {
  const p = state.player;
  const teamObj = state.teams.find((t) => t.id === p.team_id);
  const teamText = teamObj
    ? `<span class="badge badge-green">${escapeHtml(teamObj.name)}</span>`
    : `<span class="badge badge-amber">Waiting for a team</span>`;

  document.getElementById("app").innerHTML = `
    <div class="card" style="margin-top:12px;text-align:center">
      <h3 style="color:var(--cyan);margin:8px 0">${escapeHtml(p.name)}</h3>
      <div style="margin:12px 0">${teamText}</div>
      <p class="muted" style="text-transform:none;letter-spacing:0.4px">The host will start the game.</p>
      <div style="margin-top:12px;text-align:left">
        ${state.teams.map((t) => `
          <div class="player-row team-accent-${t.id}">
            <div class="row"><span class="team-dot"></span><strong>${escapeHtml(t.name)}</strong></div>
            <span class="muted" style="text-transform:none;letter-spacing:0">${t.players.map((m) => escapeHtml(m.name)).join(", ") || "Empty"}</span>
          </div>
        `).join("")}
      </div>
    </div>
  `;
}

function phaseLabel() {
  const map = {
    giving_hints: "Writing Clues",
    voting: `Guessing ${state.active_team_name || ""}`,
    turn_reveal: `${state.active_team_name || ""} Reveal`,
    round_standings: "Standings",
    tiebreaker: "Tiebreaker",
    game_over: "Game Over",
  };
  return map[state.phase] || state.phase;
}

function renderDigitRow(digits, matches) {
  return `<div class="code-pill-row">${(digits || []).map((d, i) => {
    const cls = matches
      ? (matches[i] ? "code-digit digit-hit" : "code-digit digit-miss")
      : "code-digit";
    return `<div class="${cls}">${escapeHtml(d ?? "?")}</div>`;
  }).join("")}</div>`;
}

let timerDeadline = null;
let timerPausedRemaining = null;
let lastPhaseKey = "";
let lastPulsedRevealKey = "";

let autoAdvanceDeadline = null;

function syncTimer() {
  const auto = state && state.timer ? state.timer.auto_advance_in : null;
  autoAdvanceDeadline = auto == null ? null : Date.now() + auto * 1000;
  const t = state && state.timer;
  if (!t || state.phase !== "voting" || !t.vote_seconds || t.remaining_seconds == null) {
    timerDeadline = null;
    timerPausedRemaining = null;
    return;
  }
  if (t.paused) {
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

function timerBadgeHtml() {
  const rem = timerRemaining();
  if (rem == null) return "";
  const paused = timerPausedRemaining != null ? " ⏸" : "";
  return `<span class="badge ${rem <= 10 ? "badge-red" : "badge-amber"}">⏱ ${rem}s${paused}</span>`;
}

function autoAdvanceText() {
  if (autoAdvanceDeadline == null) return "";
  const secs = Math.max(0, Math.ceil((autoAdvanceDeadline - Date.now()) / 1000));
  if (state.phase === "tiebreaker") return `Final result in ${secs}s`;
  if (state.phase === "round_standings") return `Round ${state.round_num + 1} starts in ${secs}s`;
  return `${state.has_more_teams_in_round ? "Next team" : "Continuing"} in ${secs}s`;
}

function updateTimerDisplay() {
  const auto = document.getElementById("autoAdvance");
  if (auto) {
    const text = autoAdvanceText();
    if (auto.textContent !== text) auto.textContent = text;
  }
  const el = document.getElementById("timerBadge");
  if (!el) return;
  const html = timerBadgeHtml();
  if (el.dataset.html !== html) {
    el.dataset.html = html;
    el.innerHTML = html;
  }
}

setInterval(updateTimerDisplay, 250);

function renderPersonalBanner() {
  const personal = state.reveal && state.reveal.personal;
  if (!personal || state.phase !== "turn_reveal") return "";
  const tone = personal.positive ? "result-banner-good" : "result-banner-bad";
  const revealKey = `${state.round_num}:${state.active_team_idx}`;
  const pulse = revealKey !== lastPulsedRevealKey ? "result-pulse" : "";
  lastPulsedRevealKey = revealKey;
  return `<div class="result-banner ${tone} ${pulse}">${escapeHtml(personal.text)}</div>`;
}

function renderPausedBanner() {
  const stalled = state.waiting_for_players || [];
  if (!stalled.length || state.phase !== "voting") return "";
  const parts = stalled.map((s) => {
    const who = (s.missing_players && s.missing_players.length)
      ? s.missing_players.join(", ")
      : s.team_name;
    return `${escapeHtml(who)}`;
  });
  return `<div class="card" style="border-color:var(--amber);background:rgba(255,176,32,.1);text-align:center">
    <span class="badge badge-amber">Paused</span>
    <div class="muted" style="margin-top:6px;text-transform:none">Waiting for ${parts.join(", ")} to reconnect...</div>
  </div>`;
}

function renderSealedEncryptorCard(myTeam) {
  const hints = myTeam.my_hints || [];
  const progress = (state.vote_progress || []).map((v) => {
    const label = v.is_own_team ? "Your team" : escapeHtml(v.guessing_team_name);
    let status = "";
    if (v.locked) {
      status = `<span class="badge badge-green">Locked</span>`;
    } else if (typeof v.agreed_count === "number" && typeof v.required_count === "number") {
      status = `<span class="badge badge-amber">${v.agreed_count}/${v.required_count} agreed</span>`;
    } else {
      status = `<span class="badge badge-amber">Deciding...</span>`;
    }
    return `<div class="row between" style="margin-top:6px"><span class="muted">${label}</span>${status}</div>`;
  }).join("");

  return `
    <div class="card sealed-card">
      <div class="row between">
        <h3 class="card-title" style="margin:0;color:var(--mag)">Message Delivered</h3>
      </div>
      <p class="muted" style="text-transform:none;letter-spacing:0.4px">Stay quiet while everyone guesses.</p>
      <div class="label-caps" style="margin:10px 0 6px">Your clues</div>
      <div>${hints.map((h, i) => `<div class="chip"><span>${escapeHtml(h)}</span><span class="muted" style="margin-left:auto;text-transform:none">${i + 1}</span></div>`).join("") || `<span class="muted">—</span>`}</div>
      ${progress ? `<div style="margin-top:12px">${progress}</div>` : ""}
    </div>
  `;
}

function renderWaitingForCodeGiver() {
  const active = state.active_team || {};
  return `
    <div class="card">
      <h3 class="card-title">Waiting for the code giver</h3>
      <p class="muted" style="margin-bottom:0;text-transform:none">
        ${escapeHtml(active.name || "Another team")}'s encryptor
        ${active.encryptor_name ? `(${escapeHtml(active.encryptor_name)})` : ""}
        is writing clues.
      </p>
    </div>
  `;
}

function canEnterHints(p, myTeam) {
  if (!p.is_encryptor || myTeam.hints_submitted) return false;
  if (state.clue_mode === "sequential") {
    return state.active_team_idx === myTeam.id;
  }
  return true;
}

function clueWarnings(myTeam) {
  const warnings = [];
  const keywords = new Set((myTeam.words || []).map(normWord));
  const used = new Set(myTeam.used_clues || []);
  const seen = new Set();
  for (let i = 0; i < 3; i++) {
    const n = normWord(draftHints[i]);
    if (!n) continue;
    if (keywords.has(n)) {
      warnings.push(`Clue ${i + 1} matches one of your team's secret keywords.`);
    }
    if (used.has(n)) {
      warnings.push(`Clue ${i + 1} was already used in an earlier round.`);
    }
    if (seen.has(n)) {
      warnings.push(`Clue ${i + 1} duplicates another clue in this set.`);
    }
    seen.add(n);
  }
  return warnings;
}

function updateHintDraft(idx, val) {
  draftHints[idx] = val;
  const counter = document.getElementById(`hintCount${idx}`);
  if (counter) counter.textContent = `${val.trim().length}/${MAX_CLUE_LENGTH}`;
  const warnBox = document.getElementById("clueWarnBox");
  if (warnBox && state && state.my_team) {
    const warns = clueWarnings(state.my_team);
    warnBox.innerHTML = warns.length
      ? warns.map((w) => `<div class="muted" style="color:var(--amber);text-transform:none">⚠ ${escapeHtml(w)}</div>`).join("")
      : "";
  }
}

function renderRevealCard() {
  const reveal = state.reveal;
  if (!reveal) return `<div class="card"><div class="muted">Waiting for host to continue...</div></div>`;

  const ownBadge = reveal.own_guess
    ? (reveal.own_guess.no_attempt
      ? `<span class="badge badge-amber">No Attempt (Disconnected)</span>`
      : `<span class="badge ${reveal.own_guess.correct ? "badge-green" : "badge-red"}">${reveal.own_guess.correct ? "Decrypted!" : "Miscommunication"}</span>`)
    : "";

  const own = reveal.own_guess
    ? `
      <div class="guess-block">
        <div class="row between">
          <strong>${escapeHtml(reveal.own_guess.guessing_team_name)}</strong>
          ${ownBadge}
        </div>
        ${reveal.own_guess.no_attempt ? `<div class="muted" style="margin-top:6px;text-transform:none">No penalty token awarded.</div>` : renderDigitRow(reveal.own_guess.guess_digits, reveal.own_guess.digit_matches)}
      </div>`
    : "";

  const intercepts = (reveal.intercepts || []).map((g) => `
    <div class="guess-block">
      <div class="row between">
        <strong>${escapeHtml(g.guessing_team_name)}</strong>
        <span class="badge ${g.no_attempt ? "badge-amber" : (g.correct ? "badge-green" : "badge-red")}">
          ${g.no_attempt ? "No Attempt" : (g.correct ? (g.practice ? "Correct · no point in round 1" : "Intercepted!") : "Missed")}
        </span>
      </div>
      ${g.no_attempt ? "" : renderDigitRow(g.guess_digits, g.digit_matches)}
    </div>
  `).join("") || `<div class="muted" style="text-transform:none">No intercept attempts this turn.</div>`;

  return `
    <div class="card" style="border-color:var(--green)">
      <h3 class="card-title" style="margin:0 0 8px">${escapeHtml(reveal.target_team_name)}'s code</h3>
      ${renderDigitRow(reveal.code_digits)}
      <div class="muted" style="margin:10px 0;text-transform:none">${(reveal.hints || []).map(escapeHtml).join(" · ")}</div>
      ${own}
      <div style="margin-top:10px">${intercepts}</div>
      <div class="muted" id="autoAdvance" style="margin-top:14px;text-align:center;text-transform:none">${autoAdvanceText()}</div>
    </div>
  `;
}

function renderStandingsCard(myTeam) {
  const st = state.status || {};
  const rows = state.teams.map((t) => `
    <div class="standings-row ${t.id === myTeam.id ? "mine" : ""}">
      <strong style="color:var(--team-${t.id})">${escapeHtml(t.name)}</strong>
      <span>Intercepts <b>${t.interceptions}/${st.win_interceptions ?? 2}</b></span>
      <span>Misses <b>${t.miscommunications}/${st.lose_miscommunications ?? 2}</b></span>
    </div>
  `).join("");
  return `
    <div class="card">
      <h3 class="card-title">After round ${state.round_num}</h3>
      ${rows}
      <div class="muted" id="autoAdvance" style="margin-top:14px;text-align:center;text-transform:none">${autoAdvanceText()}</div>
    </div>
  `;
}

function clueBoardHtml(team) {
  return [1, 2, 3, 4].map((n) => {
    const chips = [];
    team.history.forEach((r) => {
      r.code.split("").forEach((d, i) => {
        if (d === String(n) && r.hints[i]) chips.push(r.hints[i]);
      });
    });
    return `
      <div class="word-box team-accent-${team.id}">
        <div class="word-num">#${n}</div>
        <div style="margin-top:4px">${chips.length ? chips.map((c) => `<span class="chip">${escapeHtml(c)}</span>`).join("") : `<span class="muted">—</span>`}</div>
      </div>
    `;
  }).join("");
}

function renderVoteCards() {
  if (!state.my_votes.length) {
    return `<div class="card"><div class="muted" style="text-transform:none">Waiting for the active team to finish guessing...</div></div>`;
  }
  return state.my_votes.map((v) => {
    const targetTeam = state.teams.find((t) => t.id === v.target_team_id);
    const hints = targetTeam && targetTeam.current_hints ? targetTeam.current_hints : [];
    const slotsHtml = [0, 1, 2].map((slot) => `
      <div class="dial-slot">
        <div class="row between">
          <span class="muted" style="text-transform:none">Clue ${slot + 1}: <strong style="color:#fff">${escapeHtml(hints[slot] || "")}</strong></span>
          <span class="badge badge-blue">${v.draft[slot] || "?"}</span>
        </div>
        <div class="dial-digits">
          ${["1", "2", "3", "4"].map((d) => `
            <button class="dial-btn ${v.draft[slot] === d ? "active" : ""}"
              ${v.can_vote ? "" : "disabled"}
              onclick="send({action:'update_draft', target_team_id:${v.target_team_id}, slot:${slot}, digit:'${d}'})">
              ${d}
            </button>
          `).join("")}
        </div>
      </div>
    `).join("");

    const statusLine = v.locked
      ? `<span class="badge badge-green">Locked In!</span>`
      : `<span class="badge badge-amber">${v.agreed_by.length}/${v.required_count} agreed</span>
         <span class="muted" style="text-transform:none">${v.agreed_by.length ? escapeHtml(v.agreed_by.join(", ")) : "Changing a digit clears agreement"}</span>`;

    const actionBtn = v.can_vote
      ? `<button class="btn btn-block ${v.i_agreed ? "btn-secondary" : (v.is_own_team ? "" : "mag fill")}"
          style="margin-top:auto"
          onclick="send({action:'toggle_agree', target_team_id:${v.target_team_id}})">
          ${v.i_agreed ? "Undo" : "Agree & Lock In"}
        </button>`
      : (!v.locked ? `<div class="muted" style="text-transform:none">Encryptor sits out own team's vote.</div>` : "");

    return `
      <div class="card" style="border-color:${v.locked ? "var(--lime)" : (v.is_own_team ? "rgba(34,230,255,.45)" : "rgba(255,60,172,.45)")};display:flex;flex-direction:column">
        <div class="row between" style="margin-bottom:10px">
          <h3 class="card-title" style="margin:0;color:${v.is_own_team ? "var(--cyan)" : "var(--mag)"}">
            ${v.is_own_team ? "Your team's code" : `${escapeHtml(v.target_team_name)}'s code`}
          </h3>
          ${!v.is_own_team && state.round_num === 1 ? `<span class="badge badge-amber">No points in round 1</span>` : ""}
        </div>
        ${slotsHtml}
        <div class="row" style="margin:10px 0">${statusLine}</div>
        ${actionBtn}
      </div>
    `;
  }).join("");
}

function renderTiebreakCard(p, myTeam) {
  const tb = state.tiebreak;
  if (!tb) return "";
  const inTie = myTeam && tb.tied_team_ids.includes(myTeam.id);
  if (!inTie) {
    return `
      <div class="card">
        <h3 class="card-title">Tiebreaker in progress</h3>
        <p class="muted" style="text-transform:none">Tied teams: ${tb.tied_team_names.map(escapeHtml).join(", ")}. Waiting for their word guesses...</p>
      </div>
    `;
  }

  return (tb.my_targets || []).map((target) => {
    const key = `${myTeam.id}:${target.target_team_id}`;
    if (!tiebreakDrafts[key]) tiebreakDrafts[key] = ["", "", "", ""];
    if (target.submitted) {
      return `
        <div class="card">
          <h3 class="card-title">Guess submitted</h3>
          <p class="muted" style="text-transform:none">Your guess for ${escapeHtml(target.target_team_name)} is in. Waiting on the host...</p>
          <div>${(target.words || []).map((w) => `<span class="chip">${escapeHtml(w)}</span>`).join("")}</div>
        </div>
      `;
    }
    return `
      <div class="card">
        <h3 class="card-title">Guess ${escapeHtml(target.target_team_name)}'s 4 words</h3>
        ${[0, 1, 2, 3].map((i) => `
          <div style="margin-bottom:8px">
            <input type="text" id="tb_${target.target_team_id}_${i}" placeholder="Word #${i + 1}"
              value="${escapeHtml(tiebreakDrafts[key][i] || "")}"
              oninput="tiebreakDrafts['${key}'][${i}]=this.value">
          </div>
        `).join("")}
        <button class="btn btn-block btn-green" onclick="submitTiebreak(${target.target_team_id})">Submit Guess</button>
      </div>
    `;
  }).join("");
}

function submitTiebreak(targetTeamId) {
  const key = `${state.my_team.id}:${targetTeamId}`;
  const words = (tiebreakDrafts[key] || ["", "", "", ""]).map((w) => w.trim());
  send({ action: "submit_tiebreak_guess", target_team_id: targetTeamId, words });
}

function renderGameOverCard() {
  const result = state.result || {};
  const scores = (result.scores || []).map((s) => `
    <div class="row between" style="margin-top:6px">
      <span>${escapeHtml(s.team_name)}</span>
      <span class="muted" style="text-transform:none">${s.interceptions} intercepts · ${s.miscommunications} misses · score ${s.score}</span>
    </div>
  `).join("");
  let headline = "Game Over";
  if (result.draw) headline = "Draw!";
  else if ((result.winners || []).length) headline = `Winner: ${result.winners.join(", ")}`;

  const publicWords = state.teams.map((t) => `
    <div class="card team-card team-accent-${t.id}" style="margin-bottom:8px">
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
    <div class="card" style="border-color:var(--green)">
      <h3 class="card-title">${escapeHtml(headline)}</h3>
      <div class="muted">${escapeHtml(result.reason || "")}</div>
      ${scores}
    </div>
    ${publicWords}
  `;
}

function renderPhaseCard(p, myTeam) {
  if (!myTeam) return "";

  if (state.phase === "game_over") return renderGameOverCard();
  if (state.phase === "tiebreaker") return renderTiebreakCard(p, myTeam);

  if (state.phase === "giving_hints") {
    if (state.clue_mode === "sequential" && state.active_team_idx !== myTeam.id) {
      return renderWaitingForCodeGiver();
    }
    if (p.is_encryptor) {
      if (myTeam.hints_submitted) return renderSealedEncryptorCard(myTeam);
      if (canEnterHints(p, myTeam)) {
        const digits = (myTeam.my_code || "").split("");
        const warns = clueWarnings(myTeam);
        return `
          <div class="card" style="border-color:rgba(255,60,172,.45);display:flex;flex-direction:column;flex:1">
            <h3 class="card-title" style="margin:0;color:var(--mag)">Your code</h3>
            <div class="code3 code-pill-row">${digits.map((d) => `<span class="code-digit">${d}</span>`).join("")}</div>
            <div class="label-caps" style="margin:4px 0 8px">One clue per number</div>
            ${[0, 1, 2].map((i) => `
              <div class="cin">
                <b>${escapeHtml(digits[i] || "?")}</b>
                <div style="min-width:0">
                  <input type="text" id="hintInput${i}" maxlength="${MAX_CLUE_LENGTH}"
                    placeholder="Clue for #${digits[i]}"
                    value="${escapeHtml(draftHints[i])}"
                    oninput="updateHintDraft(${i}, this.value)">
                  <div class="muted" id="hintCount${i}" style="text-align:right;font-size:10px;margin-top:2px">${draftHints[i].trim().length}/${MAX_CLUE_LENGTH}</div>
                </div>
              </div>
            `).join("")}
            <div id="clueWarnBox" style="margin:6px 0">
              ${warns.map((w) => `<div class="muted" style="color:var(--amber);text-transform:none">⚠ ${escapeHtml(w)}</div>`).join("")}
            </div>
            <button class="btn btn-block mag fill" style="margin-top:auto" onclick="submitMyHints()">Send Clues</button>
          </div>
        `;
      }
    }
    const encName = state.teams.find((t) => t.id === myTeam.id)?.encryptor_name || "Teammate";
    return `
      <div class="card">
        <h3 class="card-title">Waiting for Clues</h3>
        <div class="muted" style="margin-bottom:10px;text-transform:none"><strong>${escapeHtml(encName)}</strong> is writing your team's clues.</div>
        ${myTeam.hints_submitted ? `<span class="badge badge-green">Your team's clues are ready!</span>` : ""}
      </div>
    `;
  }

  if (state.phase === "voting") {
    // Only seal the Encryptor during their OWN team's decoding turn!
    // During the opponent's turn, Encryptor participates in intercepting & team chat.
    if (p.is_encryptor && state.active_team_idx === myTeam.id) {
      return renderSealedEncryptorCard(myTeam);
    }
    return renderVoteCards();
  }

  if (state.phase === "turn_reveal") return renderRevealCard();
  if (state.phase === "round_standings") return renderStandingsCard(myTeam);
  return "";
}

function renderChatMessages(msgs) {
  if (!msgs.length) {
    return `<div class="muted" style="text-transform:none">No messages yet.</div>`;
  }
  return msgs.map((m) => `
    <div class="chat-msg ${m.kind === "quick" ? "quick" : ""}">
      <strong>${escapeHtml(m.player_name)}:</strong> ${escapeHtml(m.text)}
    </div>
  `).join("");
}

function renderTeamChatCard(myTeam) {
  if (!myTeam) return "";
  if (state.player && state.player.encryptor_locked) {
    return `
      <div class="card">
        <div class="row between" style="margin-bottom:8px">
          <h3 class="card-title" style="margin:0">Team Chat</h3>
        </div>
        <div class="chat-feed" id="chatFeed">${renderChatMessages(myTeam.chat || [])}</div>
        <div class="muted" style="margin-top:10px;text-transform:none">Chat unlocks after the reveal.</div>
      </div>
    `;
  }
  const msgs = myTeam.chat || [];
  return `
    <div class="card">
      <div class="row between" style="margin-bottom:8px">
        <h3 class="card-title" style="margin:0">Team Chat</h3>
      </div>
      <div class="chat-feed" id="chatFeed">${renderChatMessages(msgs)}</div>
      <div class="row" style="flex-wrap:nowrap">
        <input type="text" id="chatInput" placeholder="Message your team..." maxlength="160" onkeydown="if(event.key==='Enter') sendCustomChat()">
        <button class="btn btn-sm" onclick="sendCustomChat()">Send</button>
      </div>
    </div>
  `;
}

function sendCustomChat() {
  const inp = document.getElementById("chatInput");
  if (!inp) return;
  const text = inp.value.trim();
  if (!text) return;
  inp.value = "";
  send({ action: "send_chat", text, kind: "text" });
}

function submitMyHints() {
  const hints = [
    (document.getElementById("hintInput0")?.value || "").trim(),
    (document.getElementById("hintInput1")?.value || "").trim(),
    (document.getElementById("hintInput2")?.value || "").trim(),
  ];
  send({ action: "submit_hints", hints });
}

function renderHistoryAndNotes(myTeam) {
  if (activeHistoryTeam >= state.teams.length) activeHistoryTeam = 0;
  const selTeam = state.teams[activeHistoryTeam];
  const tabs = state.teams.map((t, idx) => `
    <button class="tab-btn ${idx === activeHistoryTeam ? "active" : ""}"
      onclick="activeHistoryTeam=${idx};renderGame()">
      ${escapeHtml(t.name)}
    </button>
  `).join("");

  const numberBoard = clueBoardHtml(selTeam);

  const locked = state.player && state.player.encryptor_locked;
  const personalVal = localStorage.getItem("decrypto_personal_notes") || "";
  const notesHtml = myTeam ? `
    <div class="card">
      <div class="tabs" style="margin-bottom:10px">
        <button class="tab-btn ${activeNotesTab === "team" ? "active" : ""}" onclick="activeNotesTab='team';renderGame()">Team Notes</button>
        <button class="tab-btn ${activeNotesTab === "personal" ? "active" : ""}" onclick="activeNotesTab='personal';renderGame()">Personal Notes</button>
      </div>
      ${locked && activeNotesTab === "team"
        ? `<div class="muted" style="text-transform:none">Team notes unlock after the reveal.</div>`
        : (activeNotesTab === "team"
          ? `<textarea id="teamNotesBox" rows="3" placeholder="Shared only with your team..." oninput="onTeamNotesInput(this.value)">${escapeHtml(myTeam.notes)}</textarea>`
          : `<textarea id="personalNotesBox" rows="3" placeholder="Private notes on this iPhone..." oninput="localStorage.setItem('decrypto_personal_notes', this.value)">${escapeHtml(personalVal)}</textarea>`)}
    </div>
  ` : "";

  return `
    <div class="card">
      <div class="row between" style="margin-bottom:10px">
        <h3 class="card-title" style="margin:0">Clue Board</h3>
        <div class="tabs">${tabs}</div>
      </div>
      <div class="grid-4">${numberBoard}</div>
    </div>
    ${notesHtml}
  `;
}

function onTeamNotesInput(val) {
  clearTimeout(notesDebounce);
  notesDebounce = setTimeout(() => {
    send({ action: "update_notes", notes: val });
  }, 250);
}

function renderGame() {
  const p = state.player;
  const myTeam = state.my_team;

  if (lastHintRound !== state.round_num) {
    lastHintRound = state.round_num;
    draftHints = ["", "", ""];
  }

  const activeElId = document.activeElement ? document.activeElement.id : null;
  if (
    activeElId === "teamNotesBox" ||
    activeElId === "personalNotesBox" ||
    activeElId === "chatInput" ||
    (activeElId && (activeElId.startsWith("tb_") || activeElId.startsWith("hintInput")))
  ) {
    if (!activeElId.startsWith("hintInput")) {
      updateTopSectionsOnly();
    }
    updateChatFeedOnly();
    return;
  }

  const phaseKey = `${state.phase}:${state.round_num}:${state.active_team_idx}`;
  const phaseChanged = phaseKey !== lastPhaseKey;
  lastPhaseKey = phaseKey;

  const interceptTarget = myTeam && state.phase === "voting" && state.active_team_idx !== myTeam.id
    ? state.teams.find((t) => t.id === state.active_team_idx)
    : null;
  const wordsHtml = interceptTarget ? `
    <div class="card team-card team-accent-${interceptTarget.id}">
      <div class="label-caps" style="margin-bottom:8px;text-align:left">${escapeHtml(interceptTarget.name)}'s past clues</div>
      ${interceptTarget.history.length
        ? `<div class="grid-4">${clueBoardHtml(interceptTarget)}</div>`
        : `<div class="muted" style="text-transform:none">No past clues yet. This is their first set.</div>`}
    </div>
  ` : myTeam ? `
    <div class="card team-card team-accent-${myTeam.id}">
      <div class="label-caps" style="margin-bottom:8px;text-align:left">Your keywords</div>
      <div class="grid-4" style="grid-template-columns:1fr 1fr;gap:5px">
        ${myTeam.words.map((w, i) => `
          <div class="keyword-chip">
            <span class="n">${i + 1}</span>
            <span>${escapeHtml(w)}</span>
          </div>
        `).join("")}
      </div>
    </div>
  ` : "";

  const teamColor = myTeam ? `var(--team-${myTeam.id})` : "var(--cyan)";
  const scrollY = window.scrollY;
  document.getElementById("app").innerHTML = `
    <div class="phone-top topbar mobile-top" style="border-bottom:1px solid rgba(34,230,255,.15);margin-bottom:0;width:calc(100% + 32px);margin-left:-16px;margin-right:-16px;box-sizing:border-box">
      <div>
        <div><strong style="color:var(--txt);font-family:var(--disp);letter-spacing:1px">${escapeHtml(p.name)}</strong></div>
        <div>R${state.round_num} · ${phaseLabel()}</div>
      </div>
      <div class="row">
        ${myTeam ? `<span style="color:${teamColor};font-family:var(--disp);letter-spacing:1px">${escapeHtml(myTeam.name)}</span>` : ""}
        <span id="timerBadge">${timerBadgeHtml()}</span>
      </div>
    </div>
    ${renderPersonalBanner()}
    ${renderPausedBanner()}
    ${wordsHtml}
    <div id="phaseCardWrap" class="${phaseChanged ? "anim-in" : ""}">${renderPhaseCard(p, myTeam)}</div>
    ${state.phase === "game_over" ? "" : renderTeamChatCard(myTeam)}
    ${state.phase === "game_over" || state.phase === "tiebreaker" ? "" : renderHistoryAndNotes(myTeam)}
  `;
  if (!phaseChanged) window.scrollTo(0, scrollY);
  scrollChatToBottom();
}

function updateTopSectionsOnly() {
  const wrap = document.getElementById("phaseCardWrap");
  if (wrap) wrap.innerHTML = renderPhaseCard(state.player, state.my_team);
}

function updateChatFeedOnly() {
  const feed = document.getElementById("chatFeed");
  if (feed && state.my_team) {
    feed.innerHTML = renderChatMessages(state.my_team.chat || []);
    scrollChatToBottom();
  }
}

function scrollChatToBottom() {
  const feed = document.getElementById("chatFeed");
  if (feed) feed.scrollTop = feed.scrollHeight;
}

function reconnectIfNeeded() {
  if (document.visibilityState !== "visible") return;
  if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
    connectWS();
  }
}

document.addEventListener("visibilitychange", reconnectIfNeeded);
window.addEventListener("pageshow", reconnectIfNeeded);
window.addEventListener("online", reconnectIfNeeded);

if (playerId && playerToken) {
  fetch("/api/join", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: playerName || "Player",
      player_id: playerId,
      token: playerToken,
    }),
  })
    .then(async (r) => {
      if (r.ok) return r.json();
      const err = await r.json().catch(() => ({}));
      if (err.detail) showError(err.detail);
      return null;
    })
    .then((data) => {
      if (data) {
        playerId = data.player_id;
        playerToken = data.token;
        localStorage.setItem("decrypto_player_id", playerId);
        localStorage.setItem("decrypto_player_token", playerToken);
        state = data.state;
        syncTimer();
        connectWS();
      } else {
        clearCredentials();
      }
      render();
    })
    .catch(() => renderJoin());
} else {
  clearCredentials();
  renderJoin();
}
