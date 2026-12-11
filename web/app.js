const inviteMessage = document.querySelector("#invite-message");
const clientId = window.RITMO_CONFIG?.clientId?.trim() ?? "";
const panelUrl = window.RITMO_CONFIG?.panelUrl || "/panel";
const statusUrl = window.RITMO_CONFIG?.statusUrl || "/api/status";
const validClientId = /^\d{15,22}$/.test(clientId);

for (const link of document.querySelectorAll("[data-panel]")) {
  link.href = panelUrl;
}

for (const link of document.querySelectorAll("[data-invite]")) {
  if (validClientId) {
    const inviteUrl = new URL("https://discord.com/oauth2/authorize");
    inviteUrl.searchParams.set("client_id", clientId);
    inviteUrl.searchParams.set("scope", "bot applications.commands");
    inviteUrl.searchParams.set("permissions", "3165184");
    link.href = inviteUrl.toString();
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  } else {
    link.href = "#convite";
    link.classList.add("is-disabled");
    link.setAttribute("aria-disabled", "true");
    link.title = "Configure o Application ID em web/config.js";
    link.addEventListener("click", (event) => event.preventDefault());
  }
}

if (!validClientId && inviteMessage) {
  inviteMessage.hidden = false;
  inviteMessage.textContent = "Configure o Application ID em web/config.js para habilitar o convite.";
}

const searchInput = document.querySelector("#command-search");
const commandRows = [...document.querySelectorAll("[data-command-row]")];
const commandCount = document.querySelector("#command-count");
const noResults = document.querySelector("#no-results");

function filterCommands() {
  const query = searchInput.value.trim().toLocaleLowerCase("pt-BR");
  let visibleCount = 0;

  for (const row of commandRows) {
    const text = `${row.dataset.search} ${row.textContent}`.toLocaleLowerCase("pt-BR");
    const isVisible = text.includes(query);
    row.hidden = !isVisible;
    visibleCount += Number(isVisible);
  }

  commandCount.textContent = `${visibleCount} ${visibleCount === 1 ? "comando" : "comandos"}`;
  noResults.hidden = visibleCount !== 0;
}

searchInput.addEventListener("input", filterCommands);

const copyStatus = document.querySelector("#copy-status");

async function copyCommand(button) {
  const command = button.dataset.copyCommand;
  let copied = false;

  try {
    await navigator.clipboard.writeText(command);
    copied = true;
  } catch {
    const temporaryInput = document.createElement("textarea");
    temporaryInput.value = command;
    temporaryInput.setAttribute("readonly", "");
    temporaryInput.style.position = "fixed";
    temporaryInput.style.opacity = "0";
    document.body.append(temporaryInput);
    temporaryInput.select();
    copied = document.execCommand("copy");
    temporaryInput.remove();
  }

  copyStatus.textContent = copied ? `${command} copiado.` : "Não foi possível copiar o comando.";
  button.textContent = copied ? "Copiado" : "Tente novamente";
  window.setTimeout(() => {
    button.textContent = "Copiar";
  }, 1400);
}

for (const button of document.querySelectorAll("[data-copy-command]")) {
  button.addEventListener("click", () => copyCommand(button));
}

const menuToggle = document.querySelector(".menu-toggle");
const siteNav = document.querySelector("#site-nav");

menuToggle.addEventListener("click", () => {
  const isOpen = menuToggle.getAttribute("aria-expanded") === "true";
  menuToggle.setAttribute("aria-expanded", String(!isOpen));
  menuToggle.setAttribute("aria-label", isOpen ? "Abrir menu" : "Fechar menu");
  siteNav.classList.toggle("is-open", !isOpen);
});

for (const link of siteNav.querySelectorAll("a")) {
  link.addEventListener("click", () => {
    menuToggle.setAttribute("aria-expanded", "false");
    menuToggle.setAttribute("aria-label", "Abrir menu");
    siteNav.classList.remove("is-open");
  });
}

const liveStatus = document.querySelector("#live-status");

function renderPublicStatus(data) {
  const state = document.querySelector("#public-status-state");
  const guilds = document.querySelector("#public-status-guilds");
  const players = document.querySelector("#public-status-players");
  const backend = document.querySelector("#public-status-backend");
  const latency = document.querySelector("#public-status-latency");
  if (!state) return;
  const healthy = Boolean(data.ok);
  state.textContent = healthy ? "Online" : "Instável";
  state.dataset.state = healthy ? "online" : "offline";
  guilds.textContent = Number(data.guilds ?? 0).toLocaleString("pt-BR");
  players.textContent = Number(data.activePlayers ?? 0).toLocaleString("pt-BR");
  backend.textContent = data.audioBackend === "lavalink" ? "Lavalink" : "FFmpeg";
  latency.textContent = data.latencyMs === null ? "latência indisponível" : `${data.latencyMs} ms de latência`;
}

async function refreshLiveStatus() {
  if (!liveStatus) return;
  try {
    const response = await fetch(statusUrl, { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("status request failed");
    const data = await response.json();
    const healthy = Boolean(data.ok);
    renderPublicStatus(data);
    liveStatus.classList.toggle("is-offline", !healthy);
    liveStatus.innerHTML = `<span class="status-dot" aria-hidden="true"></span> ${healthy ? "Bot online e pronto para tocar" : "Bot em manutenção — veja o status"}`;
  } catch {
    renderPublicStatus({ ok: false, guilds: 0, activePlayers: 0, audioBackend: "—", latencyMs: null });
    liveStatus.classList.add("is-offline");
    liveStatus.innerHTML = '<span class="status-dot" aria-hidden="true"></span> Status indisponível';
  }
}

refreshLiveStatus();
window.setInterval(refreshLiveStatus, 30000);
