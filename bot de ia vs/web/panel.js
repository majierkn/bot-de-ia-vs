const loginState = document.querySelector("#login-state");
const panelContent = document.querySelector("#panel-content");
const workspace = document.querySelector("#panel-workspace");
const noGuilds = document.querySelector("#no-guilds");
const notice = document.querySelector("#notice");
const guildSelect = document.querySelector("#guild-select");
const accountName = document.querySelector("#account-name");
const accountAvatar = document.querySelector("#account-avatar");
const logoutButton = document.querySelector("#logout-button");
const queueList = document.querySelector("#queue-list");
const state = { csrfToken: "", guildId: "", guilds: [], accessLevel: "none" };
let playerRefreshInFlight = false;
let playerSocket = null;
let playerSocketReconnect = null;
let playerSocketFailures = 0;
const intentionallyClosedSockets = new WeakSet();

function showNotice(message) {
  notice.textContent = message;
  notice.hidden = !message;
}

async function requestApi(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("Accept", "application/json");
  if (options.body) headers.set("Content-Type", "application/json");
  if (options.method && options.method !== "GET") {
    headers.set("X-CSRF-Token", state.csrfToken);
  }

  const response = await fetch(path, {
    ...options,
    headers,
    credentials: "same-origin",
  });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    loginState.hidden = false;
    panelContent.hidden = true;
    throw new Error("Sua sessão expirou. Entre novamente com o Discord.");
  }
  if (!response.ok) throw new Error(data.detail || "Não foi possível concluir a solicitação.");
  return data;
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return "Ao vivo / duração desconhecida";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const remainder = seconds % 60;
  return hours
    ? `${hours}:${String(minutes).padStart(2, "0")}:${String(remainder).padStart(2, "0")}`
    : `${minutes}:${String(remainder).padStart(2, "0")}`;
}

function setControlState(player) {
  const active = player.connected;
  const hasTrack = Boolean(player.current);
  document.querySelector('[data-action="pause"]').disabled = !active || player.state !== "playing";
  document.querySelector('[data-action="resume"]').disabled = !active || player.state !== "paused";
  document.querySelector('[data-action="skip"]').disabled = !active || !hasTrack;
  document.querySelector('[data-action="stop"]').disabled = !active;
  document.querySelector('[data-action="leave"]').disabled = !active;
  document.querySelector("#shuffle-button").disabled = !active || player.queue.length < 2;
  document.querySelector("#clear-button").disabled = !active || player.queue.length === 0;
  document.querySelector("#volume-level").disabled = !active;
  document.querySelector("#loop-mode").disabled = !active;
  document.querySelector("#filter-mode").disabled = !active;
  document.querySelector("#autoplay-mode").disabled = !active;
  document.querySelector("#lyrics-button").disabled = !active || !hasTrack;
  document.querySelector("#connection-state").classList.toggle("is-connected", active);
  document.querySelector("#connection-state").textContent = active
    ? `Conectado · ${player.channel}`
    : "Desconectado";
}

function renderQueue(queue) {
  queueList.replaceChildren();
  document.querySelector("#queue-count").textContent = String(queue.length);
  document.querySelector("#queue-empty").hidden = queue.length !== 0;

  queue.forEach((track, index) => {
    const row = document.createElement("li");
    row.className = "queue-item";

    const position = document.createElement("span");
    position.className = "queue-position";
    position.textContent = String(index + 1).padStart(2, "0");

    const metadata = document.createElement("div");
    const title = document.createElement("p");
    title.className = "queue-track-title";
    title.textContent = track.title;
    const requester = document.createElement("p");
    requester.className = "queue-track-requester";
    requester.textContent = `${track.requester} · ${formatDuration(track.duration)}`;
    metadata.append(title, requester);

    const removeButton = document.createElement("button");
    removeButton.className = "queue-remove";
    removeButton.type = "button";
    removeButton.dataset.removePosition = String(index + 1);
    removeButton.textContent = "Remover";
    removeButton.setAttribute("aria-label", `Remover ${track.title} da fila`);
    const controls = document.createElement("div");
    controls.className = "queue-item-controls";
    const moveButton = document.createElement("button");
    moveButton.className = "queue-remove";
    moveButton.type = "button";
    moveButton.dataset.queueMove = String(index + 1);
    moveButton.textContent = "Mover para o início";
    moveButton.setAttribute("aria-label", `Mover ${track.title} para o início da fila`);
    const jumpButton = document.createElement("button");
    jumpButton.className = "queue-remove";
    jumpButton.type = "button";
    jumpButton.dataset.queueJump = String(index + 1);
    jumpButton.textContent = "Tocar em seguida";
    jumpButton.setAttribute("aria-label", `Tocar ${track.title} em seguida`);
    controls.append(moveButton, jumpButton, removeButton);
    row.append(position, metadata, controls);
    queueList.append(row);
  });
}

function renderPlayer(player) {
  const title = document.querySelector("#now-playing-title");
  const requester = document.querySelector("#track-requester");
  const trackLink = document.querySelector("#track-link");
  const trackArt = document.querySelector("#track-art");
  const placeholder = document.querySelector("#track-art-placeholder");
  const progress = document.querySelector("#track-progress");
  const progressFill = document.querySelector("#track-progress-fill");
  const progressBar = document.querySelector(".track-progress-bar");
  const progressPosition = document.querySelector("#track-position");
  const progressDuration = document.querySelector("#track-duration");

  if (player.current) {
    title.textContent = player.current.title;
    requester.textContent = `${player.current.requester} · ${formatDuration(player.current.duration)}`;
    const trackUrl = new URL(player.current.url);
    trackLink.href = ["https:", "http:"].includes(trackUrl.protocol) ? trackUrl.href : "#";
    trackLink.hidden = trackLink.href === "#";
    if (player.current.thumbnail) {
      trackArt.src = player.current.thumbnail;
      trackArt.hidden = false;
      placeholder.hidden = true;
    } else {
      trackArt.hidden = true;
      placeholder.hidden = false;
    }
    const hasProgress = Number.isFinite(player.position)
      && Number.isFinite(player.current.duration)
      && player.current.duration > 0;
    progress.hidden = !hasProgress;
    if (hasProgress) {
      const percentage = Math.min(100, Math.max(0, (player.position / player.current.duration) * 100));
      progressFill.style.width = `${percentage}%`;
      progressPosition.textContent = formatDuration(player.position);
      progressDuration.textContent = formatDuration(player.current.duration);
      progressBar.setAttribute("aria-valuenow", String(Math.round(percentage)));
      progressBar.dataset.duration = String(player.current.duration);
      progressBar.classList.toggle("is-seekable", player.connected && player.current !== null);
    }
  } else {
    title.textContent = "Nada tocando";
    requester.textContent = player.connected
      ? "Adicione uma faixa para começar."
      : "Entre em um canal de voz para começar.";
    trackLink.hidden = true;
    trackArt.hidden = true;
    placeholder.hidden = false;
    progress.hidden = true;
    progressBar.classList.remove("is-seekable");
  }

  const volume = document.querySelector("#volume-level");
  volume.value = String(player.volume);
  document.querySelector("#volume-value").textContent = `${player.volume}%`;
  document.querySelector("#loop-mode").value = player.loopMode;
  document.querySelector("#autoplay-mode").value = player.autoplayMode || "disabled";
  setControlState(player);
  renderQueue(player.queue);
}

async function refreshPlayer() {
  if (!state.guildId || panelContent.hidden || playerRefreshInFlight) return;
  playerRefreshInFlight = true;
  try {
    const player = await requestApi(`/api/guilds/${state.guildId}/player`);
    renderPlayer(player);
    document.querySelector("#last-updated").textContent = `Atualizado às ${new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })}`;
  } finally {
    playerRefreshInFlight = false;
  }
}

function closePlayerSocket() {
  if (playerSocketReconnect !== null) {
    window.clearTimeout(playerSocketReconnect);
    playerSocketReconnect = null;
  }
  if (playerSocket !== null) {
    intentionallyClosedSockets.add(playerSocket);
    playerSocket.close();
    playerSocket = null;
  }
}

function connectPlayerSocket() {
  closePlayerSocket();
  if (!state.guildId || panelContent.hidden) return;
  const guildId = state.guildId;
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(`${protocol}//${window.location.host}/ws/guilds/${guildId}/player`);
  playerSocket = socket;
  document.querySelector("#last-updated").textContent = "Conectando ao player…";
  socket.addEventListener("open", () => {
    playerSocketFailures = 0;
    if (state.guildId === guildId) document.querySelector("#last-updated").textContent = "Conexão ao vivo";
  });
  socket.addEventListener("message", (event) => {
    try {
      const message = JSON.parse(event.data);
      if (state.guildId === guildId && message.type === "player") {
        renderPlayer(message.data);
        document.querySelector("#last-updated").textContent = `Ao vivo · ${new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })}`;
      }
    } catch {
      // O polling continua sendo a rede de segurança para mensagens inválidas.
    }
  });
  socket.addEventListener("error", () => socket.close());
  socket.addEventListener("close", (event) => {
    if (intentionallyClosedSockets.has(socket)) {
      intentionallyClosedSockets.delete(socket);
      return;
    }
    if (state.guildId !== guildId || panelContent.hidden) return;
    if ([4401, 4403].includes(event.code)) return;
    playerSocket = null;
    playerSocketFailures += 1;
    const delay = Math.min(1000 * 2 ** Math.min(playerSocketFailures, 5), 30000);
    document.querySelector("#last-updated").textContent = "Reconectando ao player…";
    playerSocketReconnect = window.setTimeout(connectPlayerSocket, delay);
  });
}

function renderXp(data) {
  const profile = data.profile;
  document.querySelector("#xp-level").textContent = String(profile.level);
  document.querySelector("#xp-total").textContent = `${profile.xp.toLocaleString("pt-BR")} XP`;
  document.querySelector("#xp-rank").textContent = `· posição #${profile.rank}`;
  document.querySelector("#xp-progress-label").textContent = `${profile.levelXp} de ${profile.nextLevelXp} XP`;
  document.querySelector("#xp-progress-percent").textContent = `${profile.progressPercent}%`;
  document.querySelector("#xp-progress-bar").style.width = `${profile.progressPercent}%`;
  document.querySelector(".xp-progress").setAttribute("aria-valuenow", String(profile.progressPercent));

  const board = document.querySelector("#xp-board-list");
  const empty = document.querySelector("#xp-board-empty");
  board.replaceChildren();
  empty.hidden = data.leaderboard.length !== 0;

  data.leaderboard.forEach((entry) => {
    const row = document.createElement("li");
    row.className = "xp-board-row";
    const place = document.createElement("span");
    place.className = "xp-board-place";
    place.textContent = `#${String(entry.rank).padStart(2, "0")}`;
    const name = document.createElement("span");
    name.className = "xp-board-name";
    name.textContent = entry.displayName;
    const score = document.createElement("span");
    score.className = "xp-board-value";
    score.textContent = `Nível ${entry.level} · ${entry.xp.toLocaleString("pt-BR")} XP`;
    row.append(place, name, score);
    board.append(row);
  });
}

async function refreshXp() {
  if (!state.guildId || panelContent.hidden) return;
  const data = await requestApi(`/api/guilds/${state.guildId}/xp`);
  renderXp(data);
}

function renderHistory(entries) {
  const list = document.querySelector("#history-list");
  const empty = document.querySelector("#history-empty");
  list.replaceChildren();
  document.querySelector("#history-count").textContent = `${entries.length} faixa(s)`;
  empty.hidden = entries.length !== 0;

  entries.forEach((entry, index) => {
    const row = document.createElement("li");
    row.className = "history-row";
    const position = document.createElement("span");
    position.className = "history-position";
    position.textContent = String(index + 1).padStart(2, "0");
    const link = document.createElement("a");
    link.className = "history-title";
    link.textContent = entry.title;
    link.href = entry.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const metadata = document.createElement("span");
    metadata.className = "history-meta";
    metadata.textContent = `${entry.requester} · ${formatDuration(entry.duration)}`;
    row.append(position, link, metadata);
    list.append(row);
  });
}

async function refreshHistory() {
  if (!state.guildId || panelContent.hidden) return;
  const data = await requestApi(`/api/guilds/${state.guildId}/history`);
  renderHistory(data);
}

function renderStats(data) {
  document.querySelector("#stats-total-plays").textContent = Number(data.totalPlays).toLocaleString("pt-BR");
  document.querySelector("#stats-unique-tracks").textContent = Number(data.uniqueTracks).toLocaleString("pt-BR");
  const list = document.querySelector("#popular-list");
  const empty = document.querySelector("#popular-empty");
  list.replaceChildren();
  empty.hidden = data.popular.length !== 0;
  data.popular.forEach((entry, index) => {
    const row = document.createElement("li");
    row.className = "popular-row";
    const place = document.createElement("span");
    place.className = "history-position";
    place.textContent = `#${String(index + 1).padStart(2, "0")}`;
    const link = document.createElement("a");
    link.className = "history-title";
    link.textContent = entry.title;
    link.href = entry.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const plays = document.createElement("span");
    plays.className = "history-meta";
    plays.textContent = `${entry.plays} reprodução(ões)`;
    row.append(place, link, plays);
    list.append(row);
  });
}

function optionalNumber(value) {
  const text = String(value ?? "").trim();
  return text ? Number(text) : null;
}

function renderSettings(settings) {
  document.querySelector("#setting-volume").value = String(settings.default_volume);
  document.querySelector("#setting-queue-limit").value = String(settings.queue_limit);
  document.querySelector("#setting-autoplay").value = settings.autoplay_mode;
  document.querySelector("#setting-loop").value = settings.loop_mode;
  document.querySelector("#setting-command-channel").value = settings.command_channel_id ?? "";
  document.querySelector("#setting-voice-channel").value = settings.voice_channel_id ?? "";
  document.querySelector("#setting-xp").checked = settings.xp_enabled;
  document.querySelector("#setting-ranking").checked = settings.ranking_enabled;
  document.querySelector("#setting-logs").checked = settings.logs_enabled;
}

function renderAudit(entries) {
  const list = document.querySelector("#audit-list");
  const empty = document.querySelector("#audit-empty");
  list.replaceChildren();
  empty.hidden = entries.length !== 0;
  entries.forEach((entry) => {
    const row = document.createElement("li");
    row.className = "audit-row";
    const action = document.createElement("strong");
    action.textContent = entry.action;
    const actor = document.createElement("span");
    actor.textContent = `Usuário ${entry.userId}`;
    const date = document.createElement("time");
    date.dateTime = entry.createdAt;
    date.textContent = new Date(entry.createdAt).toLocaleString("pt-BR");
    row.append(action, actor, date);
    list.append(row);
  });
}

async function refreshSettings() {
  if (!state.guildId || panelContent.hidden) return;
  const isAdmin = state.accessLevel === "admin";
  document.querySelectorAll("[data-admin-only]").forEach((item) => { item.hidden = !isAdmin; });
  if (!isAdmin) return;
  const [settings, audit] = await Promise.all([
    requestApi(`/api/guilds/${state.guildId}/settings`),
    requestApi(`/api/guilds/${state.guildId}/audit`),
  ]);
  renderSettings(settings);
  renderAudit(audit);
  document.querySelector("#settings-access").textContent = "Alterações exigem permissão de administrador";
}

async function refreshStats() {
  if (!state.guildId || panelContent.hidden) return;
  const data = await requestApi(`/api/guilds/${state.guildId}/stats`);
  renderStats(data);
}

async function submitControl(payload) {
  try {
    const player = await requestApi(`/api/guilds/${state.guildId}/control`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    renderPlayer(player);
    showNotice("Controle atualizado.");
  } catch (error) {
    showNotice(error.message);
  }
}

async function loadPanel() {
  try {
    const user = await requestApi("/api/session");
    state.csrfToken = user.csrfToken;
    loginState.hidden = true;
    panelContent.hidden = false;
    accountName.hidden = false;
    accountName.textContent = user.displayName;
    document.querySelector("#sidebar-account-name").textContent = user.displayName;
    logoutButton.hidden = false;
    if (user.avatarUrl) {
      accountAvatar.src = user.avatarUrl;
      accountAvatar.hidden = false;
    }

    const guilds = await requestApi("/api/guilds");
    state.guilds = guilds;
    guildSelect.replaceChildren();
    guilds.forEach((guild) => {
      const option = document.createElement("option");
      option.value = String(guild.id);
      option.textContent = guild.name;
      guildSelect.append(option);
    });

    noGuilds.hidden = guilds.length !== 0;
    workspace.hidden = guilds.length === 0;
    if (guilds.length) {
      state.guildId = guildSelect.value;
      state.accessLevel = guilds.find((guild) => String(guild.id) === state.guildId)?.accessLevel || "member";
      await Promise.all([refreshPlayer(), refreshXp(), refreshHistory(), refreshStats(), refreshSettings()]);
      connectPlayerSocket();
    }
  } catch (error) {
    if (!loginState.hidden) return;
    showNotice(error.message);
  }
}

for (const link of document.querySelectorAll(".sidebar-link[href^='#']")) {
  link.addEventListener("click", () => {
    document.querySelectorAll(".sidebar-link").forEach((item) => item.classList.remove("is-active"));
    link.classList.add("is-active");
  });
}

guildSelect.addEventListener("change", async () => {
  state.guildId = guildSelect.value;
  state.accessLevel = state.guilds.find((guild) => String(guild.id) === state.guildId)?.accessLevel || "member";
  connectPlayerSocket();
  showNotice("");
  await Promise.all([refreshPlayer(), refreshXp(), refreshHistory(), refreshStats(), refreshSettings()]).catch((error) => showNotice(error.message));
});

document.querySelector("#play-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = document.querySelector("#track-query");
  const button = event.currentTarget.querySelector("button[type='submit']");
  button.disabled = true;
  try {
    const player = await requestApi(`/api/guilds/${state.guildId}/play`, {
      method: "POST",
      body: JSON.stringify({ query: input.value }),
    });
    renderPlayer(player);
    input.value = "";
    showNotice("Faixa adicionada à fila.");
    await refreshXp();
  } catch (error) {
    showNotice(error.message);
  } finally {
    button.disabled = false;
  }
});

document.querySelectorAll("[data-action]").forEach((button) => {
  button.addEventListener("click", () => submitControl({ action: button.dataset.action }));
});

document.querySelector("#lyrics-button").addEventListener("click", async () => {
  try {
    const payload = await requestApi(`/api/guilds/${state.guildId}/lyrics`);
    document.querySelector("#lyrics-content").textContent = payload.lyrics;
    document.querySelector("#lyrics-panel").hidden = false;
  } catch (error) {
    showNotice(error.message);
  }
});

document.querySelector("#lyrics-close").addEventListener("click", () => {
  document.querySelector("#lyrics-panel").hidden = true;
});

document.querySelector("#shuffle-button").addEventListener("click", () => submitControl({ action: "shuffle" }));
document.querySelector("#clear-button").addEventListener("click", () => submitControl({ action: "clear" }));
document.querySelector("#loop-mode").addEventListener("change", (event) => {
  submitControl({ action: "loop", loop_mode: event.currentTarget.value });
});
document.querySelector("#filter-mode").addEventListener("change", (event) => {
  submitControl({ action: "filter", filter_mode: event.currentTarget.value });
});
document.querySelector("#autoplay-mode").addEventListener("change", (event) => {
  submitControl({ action: "autoplay", autoplay_mode: event.currentTarget.value });
});
document.querySelector(".track-progress-bar").addEventListener("click", (event) => {
  const bar = event.currentTarget;
  const duration = Number(bar.dataset.duration);
  if (!Number.isFinite(duration) || bar.classList.contains("is-seekable") === false) return;
  const bounds = bar.getBoundingClientRect();
  const percentage = Math.min(1, Math.max(0, (event.clientX - bounds.left) / bounds.width));
  submitControl({ action: "seek", position_seconds: Math.round(duration * percentage) });
});

queueList.addEventListener("click", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const button = target.closest("[data-remove-position], [data-queue-move], [data-queue-jump]");
  if (!button) return;
  if (button.hasAttribute("data-remove-position")) {
    submitControl({ action: "remove", position: Number(button.dataset.removePosition) });
  } else if (button.hasAttribute("data-queue-move")) {
    submitControl({ action: "move", position: Number(button.dataset.queueMove), destination: 1 });
  } else {
    submitControl({ action: "jump", position: Number(button.dataset.queueJump) });
  }
});

const volumeInput = document.querySelector("#volume-level");
volumeInput.addEventListener("input", () => {
  document.querySelector("#volume-value").textContent = `${volumeInput.value}%`;
});
volumeInput.addEventListener("change", async () => {
  try {
    const player = await requestApi(`/api/guilds/${state.guildId}/volume`, {
      method: "POST",
      body: JSON.stringify({ level: Number(volumeInput.value) }),
    });
    renderPlayer(player);
  } catch (error) {
    showNotice(error.message);
  }
});

logoutButton.addEventListener("click", async () => {
  try {
    closePlayerSocket();
    await requestApi("/api/auth/logout", { method: "POST" });
    window.location.assign("/panel");
  } catch (error) {
    showNotice(error.message);
  }
});

document.querySelector("#refresh-button").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await Promise.all([refreshPlayer(), refreshXp(), refreshHistory(), refreshStats(), refreshSettings()]);
    showNotice("Painel atualizado.");
  } catch (error) {
    showNotice(error.message);
  } finally {
    button.disabled = false;
  }
});

document.querySelector("#settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const settings = await requestApi(`/api/guilds/${state.guildId}/settings`, {
      method: "PATCH",
      body: JSON.stringify({
        default_volume: Number(document.querySelector("#setting-volume").value),
        queue_limit: Number(document.querySelector("#setting-queue-limit").value),
        autoplay_mode: document.querySelector("#setting-autoplay").value,
        loop_mode: document.querySelector("#setting-loop").value,
        command_channel_id: optionalNumber(document.querySelector("#setting-command-channel").value),
        voice_channel_id: optionalNumber(document.querySelector("#setting-voice-channel").value),
        xp_enabled: document.querySelector("#setting-xp").checked,
        ranking_enabled: document.querySelector("#setting-ranking").checked,
        logs_enabled: document.querySelector("#setting-logs").checked,
      }),
    });
    renderSettings(settings);
    await refreshSettings();
    showNotice("Configurações salvas e registradas na auditoria.");
  } catch (error) {
    showNotice(error.message);
  }
});

document.querySelector("#settings-reset").addEventListener("click", async () => {
  if (!window.confirm("Restaurar todas as configurações deste servidor?")) return;
  try {
    const settings = await requestApi(`/api/guilds/${state.guildId}/settings/reset`, { method: "POST" });
    renderSettings(settings);
    await refreshSettings();
    showNotice("Configurações restauradas.");
  } catch (error) {
    showNotice(error.message);
  }
});

loadPanel();
window.setInterval(() => {
  if (!playerSocket || playerSocket.readyState !== WebSocket.OPEN) {
    refreshPlayer().catch((error) => showNotice(error.message));
  }
}, 5000);
window.setInterval(() => refreshXp().catch((error) => showNotice(error.message)), 30000);
window.setInterval(() => refreshHistory().catch((error) => showNotice(error.message)), 30000);
window.setInterval(() => refreshStats().catch((error) => showNotice(error.message)), 30000);
window.setInterval(() => refreshSettings().catch((error) => showNotice(error.message)), 30000);
