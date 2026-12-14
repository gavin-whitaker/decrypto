let ws = null;
let state = null;
let playerId = localStorage.getItem("decrypto_player_id") || "";
let playerName = localStorage.getItem("decrypto_player_name") || "";
let activeHistoryTeam = 0;
let activeNotesTab = "team";
let draftHints = ["", "", ""];
let lastHintRound = -1;
let notesDebounce = null;
let tiebreakDrafts = {};

const QUICK_CHATS = [
  "Lock it in! 🔒",
  "Wait, change it! ✋",
  "Trust me 👀",
  "Think #1",
  "Think #2",
  "Think #3",
  "Think #4",
  "No clue 😅",
];

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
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
    body: JSON.stringify({ name, player_id: playerId || null }),
  });
  const data = await res.json();
  if (!res.ok) {
    showError(data.detail || "Could not join game.");
    return;
  }
  playerId = data.player_id;
  playerName = name;
  localStorage.setItem("decrypto_player_id", playerId);
  localStorage.setItem("decrypto_player_name", playerName);
  state = data.state;
  connectWS();
  render();
}

function connectWS() {
  if (!playerId) return;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws/player/${playerId}`);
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
        localStorage.removeItem("decrypto_player_id");
        playerId = "";
        ws.close();
        renderJoin();
        return;
      }
      render();
    }
  };
  ws.onclose = () => {
    if (playerId) setTimeout(connectWS, 1500);
  };
}

function send(payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  }
}

function renderJoin() {
  document.getElementById("app").innerHTML = `
    <div class="card" style="margin-top:28px;text-align:center">
      <img src="/static/logo.png" class="brand-logo-lg" alt="Decrypto">
      <h1 class="title" style="margin-bottom:6px">Decrypto Party</h1>
      <p class="muted" style="margin-top:0">Enter your name to join the room.</p>
      <input type="text" id="joinNameInput" placeholder="Your nickname" maxlength="24" value="${escapeHtml(playerName)}" style="margin-bottom:12px;text-align:center">
      <button class="btn btn-block" onclick="submitJoin()">Join Game</button>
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
  if (!playerId || !state || !state.registered) {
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
    ? `<span class="badge badge-green">Assigned: ${escapeHtml(teamObj.name)}</span>`
    : `<span class="badge badge-amber">Waiting for host to assign your team...</span>`;

  document.getElementById("app").innerHTML = `
    <div class="card" style="margin-top:16px">
      <div class="row between">
        <h1 class="title">Lobby</h1>
        <span class="badge badge-blue">${escapeHtml(p.name)}</span>
      </div>
      <div style="margin:12px 0">${teamText}</div>
      <p class="muted">The host assigns teams and starts the game from the laptop.</p>
      <div style="margin-top:12px">
        ${state.teams.map((t) => `
          <div class="player-row team-accent-${t.id}">
            <div class="row"><span class="team-dot"></span><strong>${escapeHtml(t.name)}</strong></div>
            <span class="muted">${t.players.map(m => escapeHtml(m.name)).join(", ") || "Empty"}</span>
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

function renderPersonalBanner() {
  const personal = state.reveal && state.reveal.personal;
  if (!personal || state.phase !== "turn_reveal") return "";
  const tone = personal.positive ? "result-banner-good" : "result-banner-bad";
  return `<div class="result-banner ${tone} result-pulse">${escapeHtml(personal.text)}</div>`;
}

function renderSealedEncryptorCard(myTeam) {
  const hints = myTeam.my_hints || [];
  const progress = (state.vote_progress || []).map((v) => {
    const label = v.is_own_team ? "Your team" : escapeHtml(v.guessing_team_name);
    const status = v.locked
      ? `<span class="badge badge-green">Locked</span>`
      : `<span class="badge badge-amber">${v.agreed_count}/${v.required_count} agreed</span>`;
    return `<div class="row between" style="margin-top:6px"><span class="muted">${label}</span>${status}</div>`;
  }).join("");

  return `
    <div class="card sealed-card">
      <div class="row between">
        <h3 class="card-title" style="margin:0">Message Delivered</h3>
        <span class="badge badge-amber">Stay Silent</span>
      </div>
      <p class="muted">You gave the message. Wait while everyone locks in their guesses.</p>
      <div class="muted" style="margin-bottom:6px">Your clues</div>
      <div>${hints.map((h) => `<span class="chip">${escapeHtml(h)}</span>`).join("") || `<span class="muted">—</span>`}</div>
      ${progress ? `<div style="margin-top:12px">${progress}</div>` : `<div class="muted" style="margin-top:12px">Waiting for voting to begin...</div>`}
    </div>
  `;
}

function renderWaitingForCodeGiver() {
  const active = state.active_team || {};
  return `
    <div class="card">
      <h3 class="card-title">Waiting for the code giver</h3>
      <p class="muted" style="margin-bottom:0">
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

function renderRevealCard() {
  const reveal = state.reveal;
  if (!reveal) return `<div class="card"><div class="muted">Waiting for host to continue...</div></div>`;

  const own = reveal.own_guess
    ? `
      <div class="guess-block">
        <div class="row between">
          <strong>${escapeHtml(reveal.own_guess.guessing_team_name)} (Decrypt)</strong>
          <span class="badge ${reveal.own_guess.correct ? "badge-green" : "badge-red"}">
            ${reveal.own_guess.correct ? "Decrypted!" : "Miscommunication"}
          </span>
        </div>
        ${renderDigitRow(reveal.own_guess.guess_digits, reveal.own_guess.digit_matches)}
      </div>`
    : "";

  const intercepts = (reveal.intercepts || []).map((g) => `
    <div class="guess-block">
      <div class="row between">
        <strong>${escapeHtml(g.guessing_team_name)} (Intercept)</strong>
        <span class="badge ${g.correct ? "badge-green" : "badge-red"}">
          ${g.correct ? "Intercepted!" : "Missed"}
        </span>
      </div>
      ${renderDigitRow(g.guess_digits, g.digit_matches)}
    </div>
  `).join("") || `<div class="muted">No intercept attempts this turn.</div>`;

  return `
    <div class="card" style="border-color:var(--green)">
      <div class="row between" style="margin-bottom:8px">
        <h3 class="card-title" style="margin:0">${escapeHtml(reveal.target_team_name)} Code Revealed</h3>
        <span class="badge badge-green">${(reveal.code || "").split("").join("-")}</span>
      </div>
      ${renderDigitRow(reveal.code_digits)}
      <div class="muted" style="margin:10px 0">${(reveal.hints || []).map(escapeHtml).join(" · ")}</div>
      ${own}
      <div style="margin-top:10px"><div class="muted" style="margin-bottom:6px">Other teams</div>${intercepts}</div>
      <div class="muted" style="margin-top:14px;text-align:center">Waiting for host to continue...</div>
    </div>
  `;
}

function renderVoteCards() {
  if (!state.my_votes.length) {
    return `<div class="card"><div class="muted">Waiting for other teams to lock in...</div></div>`;
  }
  return state.my_votes.map((v) => {
    const targetTeam = state.teams.find((t) => t.id === v.target_team_id);
    const hints = targetTeam && targetTeam.current_hints ? targetTeam.current_hints : [];
    const slotsHtml = [0, 1, 2].map((slot) => `
      <div class="dial-slot">
        <div class="row between">
          <span class="muted">Clue ${slot + 1}: <strong style="color:#fff">${escapeHtml(hints[slot] || "")}</strong></span>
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
         <span class="muted">${v.agreed_by.length ? escapeHtml(v.agreed_by.join(", ")) : "Moving any dial resets votes"}</span>`;

    const actionBtn = v.can_vote
      ? `<button class="btn btn-block ${v.i_agreed ? "btn-secondary" : "btn-green"}"
          onclick="send({action:'toggle_agree', target_team_id:${v.target_team_id}})">
          ${v.i_agreed ? "Undo Agree (Waiting on team)" : "Agree & Lock In"}
        </button>`
      : (!v.locked ? `<div class="muted">Encryptor sits out own team's vote.</div>` : "");

    return `
      <div class="card" style="border-color:${v.locked ? "var(--green)" : "var(--accent)"}">
        <div class="row between" style="margin-bottom:10px">
          <h3 class="card-title" style="margin:0">
            ${v.is_own_team ? "Decrypt Your Team" : `Intercept ${escapeHtml(v.target_team_name)}`}
          </h3>
          ${v.is_own_team ? `<span class="badge badge-blue">Own Team</span>` : `<span class="badge badge-amber">Intercept</span>`}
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
        <p class="muted">Tied teams: ${tb.tied_team_names.map(escapeHtml).join(", ")}. Waiting for their word guesses...</p>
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
          <p class="muted">Your guess for ${escapeHtml(target.target_team_name)} is in. Waiting on the host...</p>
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
      <span class="muted">${s.interceptions} intercepts · ${s.miscommunications} misses · score ${s.score}</span>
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
        return `
          <div class="card" style="border-color:var(--accent)">
            <div class="row between">
              <h3 class="card-title" style="margin:0">You Are Encryptor!</h3>
              <span class="badge badge-amber">Secret Code</span>
            </div>
            <div class="code-pill-row">${digits.map((d) => `<div class="code-digit">${d}</div>`).join("")}</div>
            <div style="margin-bottom:8px"><input type="text" id="hintInput0" placeholder="Clue 1 (for #${digits[0]})" value="${escapeHtml(draftHints[0])}" oninput="draftHints[0]=this.value"></div>
            <div style="margin-bottom:8px"><input type="text" id="hintInput1" placeholder="Clue 2 (for #${digits[1]})" value="${escapeHtml(draftHints[1])}" oninput="draftHints[1]=this.value"></div>
            <div style="margin-bottom:10px"><input type="text" id="hintInput2" placeholder="Clue 3 (for #${digits[2]})" value="${escapeHtml(draftHints[2])}" oninput="draftHints[2]=this.value"></div>
            <button class="btn btn-block" onclick="submitMyHints()">Send 3 Clues</button>
          </div>
        `;
      }
    }
    const encName = state.teams.find((t) => t.id === myTeam.id)?.encryptor_name || "Teammate";
    return `
      <div class="card">
        <h3 class="card-title">Waiting for Clues</h3>
        <div class="muted" style="margin-bottom:10px">Encryptor: <strong>${escapeHtml(encName)}</strong></div>
        ${!myTeam.hints_submitted
          ? `<button class="btn btn-secondary btn-sm" onclick="send({action:'take_encryptor'})">Take Over as Encryptor</button>`
          : `<span class="badge badge-green">Your team's clues are ready!</span>`}
      </div>
    `;
  }

  if (state.phase === "voting") {
    if (p.encryptor_locked && myTeam.hints_submitted) {
      // Show sealed screen plus any intercept vote cards they can still play
      const interceptVotes = (state.my_votes || []).filter((v) => !v.is_own_team);
      if (!interceptVotes.length) return renderSealedEncryptorCard(myTeam);
      const sealed = renderSealedEncryptorCard(myTeam);
      const saved = state.my_votes;
      state.my_votes = interceptVotes;
      const votes = renderVoteCards();
      state.my_votes = saved;
      return sealed + votes;
    }
    return renderVoteCards();
  }

  if (state.phase === "turn_reveal") return renderRevealCard();
  return "";
}

function renderChatMessages(msgs) {
  if (!msgs.length) {
    return `<div class="muted">No messages yet. Whisper silently to your team!</div>`;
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
          <h3 class="card-title" style="margin:0">Silent Team Chat</h3>
          <span class="badge badge-amber">Encryptor Locked</span>
        </div>
        <div class="chat-feed" id="chatFeed">${renderChatMessages(myTeam.chat || [])}</div>
        <div class="muted" style="margin-top:10px">Encryptors stay silent until their code is revealed.</div>
      </div>
    `;
  }
  const msgs = myTeam.chat || [];
  return `
    <div class="card">
      <div class="row between" style="margin-bottom:8px">
        <h3 class="card-title" style="margin:0">Silent Team Chat</h3>
        <span class="badge badge-blue">Team Only</span>
      </div>
      <div class="chat-feed" id="chatFeed">${renderChatMessages(msgs)}</div>
      <div class="quick-chips">
        ${QUICK_CHATS.map((q) => `<button class="quick-chip" onclick="sendQuickChat('${escapeHtml(q)}')">${escapeHtml(q)}</button>`).join("")}
      </div>
      <div class="row" style="flex-wrap:nowrap">
        <input type="text" id="chatInput" placeholder="Message your team..." maxlength="160" onkeydown="if(event.key==='Enter') sendCustomChat()">
        <button class="btn btn-sm" onclick="sendCustomChat()">Send</button>
      </div>
    </div>
  `;
}

function sendQuickChat(text) {
  send({ action: "send_chat", text, kind: "quick" });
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
        <div style="margin-top:4px">${chips.length ? chips.map((c) => `<span class="chip">${escapeHtml(c)}</span>`).join("") : `<span class="muted">—</span>`}</div>
      </div>
    `;
  }).join("");

  const locked = state.player && state.player.encryptor_locked;
  const personalVal = localStorage.getItem("decrypto_personal_notes") || "";
  const notesHtml = myTeam ? `
    <div class="card">
      <div class="tabs" style="margin-bottom:10px">
        <button class="tab-btn ${activeNotesTab === "team" ? "active" : ""}" onclick="activeNotesTab='team';renderGame()">Team Notes</button>
        <button class="tab-btn ${activeNotesTab === "personal" ? "active" : ""}" onclick="activeNotesTab='personal';renderGame()">Personal Notes</button>
      </div>
      ${locked && activeNotesTab === "team"
        ? `<div class="muted">Encryptors stay silent until their code is revealed.</div>`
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
  if (activeElId === "teamNotesBox" || activeElId === "personalNotesBox" || activeElId === "chatInput" || (activeElId && activeElId.startsWith("tb_"))) {
    updateTopSectionsOnly();
    updateChatFeedOnly();
    return;
  }

  let timerBadge = "";
  if (state.phase === "voting" && state.timer.vote_seconds) {
    const rem = state.timer.remaining_seconds ?? 0;
    timerBadge = `<span class="badge ${rem <= 10 ? "badge-red" : "badge-amber"}">⏱ ${rem}s</span>`;
  }

  const wordsHtml = myTeam ? `
    <div class="card team-card team-accent-${myTeam.id}">
      <div class="row between" style="margin-bottom:10px">
        <div class="row"><span class="team-dot"></span><h3 class="card-title" style="margin:0">Your Secret Words</h3></div>
        <span class="badge badge-blue">Locked</span>
      </div>
      <div class="grid-4">
        ${myTeam.words.map((w, i) => `
          <div class="word-box">
            <div class="word-num">${i + 1}</div>
            <div class="word-text">${escapeHtml(w)}</div>
          </div>
        `).join("")}
      </div>
    </div>
  ` : "";

  document.getElementById("app").innerHTML = `
    <div class="topbar">
      <div>
        <div class="row">
          <strong>${escapeHtml(p.name)}</strong>
          ${myTeam ? `<span class="badge badge-blue">${escapeHtml(myTeam.name)}</span>` : ""}
        </div>
        <div class="muted">Round ${state.round_num} · ${phaseLabel()}</div>
      </div>
      <div class="row">${timerBadge}</div>
    </div>
    ${renderPersonalBanner()}
    ${wordsHtml}
    <div id="phaseCardWrap">${renderPhaseCard(p, myTeam)}</div>
    ${state.phase === "game_over" ? "" : renderTeamChatCard(myTeam)}
    ${state.phase === "game_over" || state.phase === "tiebreaker" ? "" : renderHistoryAndNotes(myTeam)}
  `;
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

if (playerId) {
  fetch("/api/join", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: playerName || "Player", player_id: playerId }),
  })
    .then((r) => (r.ok ? r.json() : null))
    .then((data) => {
      if (data) {
        state = data.state;
        connectWS();
      } else {
        localStorage.removeItem("decrypto_player_id");
        playerId = "";
      }
      render();
    })
    .catch(() => renderJoin());
} else {
  renderJoin();
}
