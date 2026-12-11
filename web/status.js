const title = document.querySelector("#status-title");
const checkedAt = document.querySelector("#checked-at");
const botStatus = document.querySelector("#bot-status");
const lavalinkStatus = document.querySelector("#lavalink-status");
const lavalinkResumed = document.querySelector("#lavalink-resumed");
const guildCount = document.querySelector("#guild-count");
const playerCount = document.querySelector("#player-count");
const audioBackend = document.querySelector("#audio-backend");
const latencyStatus = document.querySelector("#latency-status");
const uptimeStatus = document.querySelector("#uptime-status");
const errorMessage = document.querySelector("#status-error");
const refreshButton = document.querySelector("#refresh-status");

async function refreshStatus() {
  refreshButton.disabled = true;
  errorMessage.hidden = true;
  try {
    const response = await fetch("/api/status", { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("status request failed");
    const data = await response.json();
    const healthy = data.ok;
    title.textContent = healthy ? "Todos os serviços operacionais" : "Atenção necessária";
    title.classList.toggle("is-healthy", healthy);
    botStatus.textContent = data.ready ? "Operacional" : "Offline";
    lavalinkStatus.textContent = data.lavalinkEnabled
      ? (data.lavalink ? "Operacional" : "Offline")
      : "Desativado";
    lavalinkResumed.textContent = data.lavalinkResumed === null
      ? "Ainda não"
      : (data.lavalinkResumed ? "Sim" : "Não");
    audioBackend.textContent = data.audioBackend === "lavalink" ? "Lavalink" : "FFmpeg";
    guildCount.textContent = data.guilds;
    playerCount.textContent = data.activePlayers;
    latencyStatus.textContent = data.latencyMs === null ? "—" : `${data.latencyMs} ms`;
    const uptime = Number(data.uptimeSeconds || 0);
    const days = Math.floor(uptime / 86400);
    const hours = Math.floor((uptime % 86400) / 3600);
    const minutes = Math.floor((uptime % 3600) / 60);
    uptimeStatus.textContent = days ? `${days}d ${hours}h` : `${hours}h ${minutes}m`;
    checkedAt.textContent = `Atualizado às ${new Date().toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" })}`;
  } catch {
    title.textContent = "Status indisponível";
    title.classList.remove("is-healthy");
    errorMessage.hidden = false;
  } finally {
    refreshButton.disabled = false;
  }
}

refreshButton.addEventListener("click", refreshStatus);
refreshStatus();
window.setInterval(refreshStatus, 30000);
