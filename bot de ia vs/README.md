# Bot de música para Discord

Bot de música em Python com `discord.py 2.x`, comandos `/music`, fila independente por servidor, painel web e dois backends de áudio: FFmpeg local ou Lavalink.

## Requisitos

- Python 3.12
- FFmpeg instalado e acessível pelo `PATH`
- Deno 2.3+ recomendado para resolver desafios JavaScript recentes do YouTube no `yt-dlp`
- Docker Desktop (opcional, recomendado para o modo Lavalink)
- Aplicação de bot criada no [Discord Developer Portal](https://discord.com/developers/applications)

No Windows, instale FFmpeg com `winget install Gyan.FFmpeg` e reinicie o terminal para atualizar o `PATH`.
No Windows, instale Deno com `winget install DenoLand.Deno`. Deno é o runtime JavaScript recomendado e já é selecionado por padrão pelo yt-dlp. Como alternativa, instale Node 22+ e defina `YTDLP_JS_RUNTIME=node` no `.env`.

## Instalação

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edite `.env` e informe o token em `DISCORD_TOKEN`. Para disponibilizar os comandos de imediato durante desenvolvimento, preencha `DEV_GUILD_ID` com o ID do servidor de teste. Sem esse valor, os comandos são sincronizados globalmente e podem demorar a aparecer.

No Developer Portal, habilite **bot** e **applications.commands** na instalação OAuth2. Dê ao bot permissões para visualizar canais, enviar mensagens, incorporar links, conectar e falar. Não é necessário habilitar intents privilegiados.

## Executar

```powershell
python main.py
```

## Comandos

- `/play` é o atalho de reprodução principal; `/music play` continua disponível para compatibilidade. `/queue view|shuffle|clear` e `/playlist save|list|load` organizam as ações sem remover os comandos antigos `/music queue`, `/music shuffle`, `/music clear`, `/music saveplaylist`, `/music playlists` e `/music loadplaylist`.
- `/music-admin settings` exibe a configuração do servidor e `/music-admin set` altera fila, volume, idioma, cargos e opções de XP. O Discord exibe esses comandos para administradores por padrão e o bot valida também proprietário e cargos configurados.
- `/sync-commands` força a sincronização e está disponível somente ao proprietário do bot.
- `/music play` busca pelo nome ou toca links do YouTube e SoundCloud; com Lavalink + LavaSrc, também pode resolver Spotify, Apple Music, Deezer e Tidal. Playlists são limitadas a 25 faixas por solicitação.
- `/music join` entra no seu canal de voz.
- `/music pause`, `/music resume`, `/music skip`, `/music stop` e `/music leave` controlam a reprodução.
- `/music queue`, `/music nowplaying`, `/music volume`, `/music seek`, `/music loop`, `/music shuffle`, `/music remove` e `/music clear` gerenciam a sessão.
- `/music status` mostra o estado do player; `/music autoplay` ativa recomendações; `/music filter` aplica efeitos quando Lavalink está ativo.
- O botão `Letras` da mensagem `/music nowplaying` e o painel web consultam o plugin LavaLyrics quando Lavalink está ativo; o bot mostra uma mensagem clara quando a faixa não possui letras.
- `/music saveplaylist`, `/music playlists` e `/music loadplaylist` mantêm playlists persistentes por servidor; `/music favorite` salva ou lista favoritos.
- `/music help` mostra a lista atualizada de comandos dentro do Discord.
- `/music rank [member]` mostra nível, XP e posição; `/music leaderboard` mostra o top 10 do servidor.
- Os controles da mensagem `/music nowplaying` expiram após cinco minutos.

Cada servidor tem sua própria fila. O bot sai do canal após cinco minutos sem músicas pendentes. O tamanho máximo da fila é 100 faixas.

### Permissões do painel

O painel verifica o membro atual do servidor e mantém o nível de acesso em cache por no máximo 45 segundos. Configurações e auditoria exigem ser dono do servidor, ter `Administrator` ou um cargo incluído em `admin_role_ids`. `Manage Guild` não concede acesso administrativo por padrão; a constante `ALLOW_MANAGE_GUILD_ADMIN` em `dashboard.py` permite habilitar essa permissão explicitamente. Os controles do player exigem que a pessoa esteja no mesmo canal de voz do bot; `stop`, `clear` e `leave` exigem DJ ou administrador.

O XP é separado por servidor: cada pedido bem-sucedido vale 5 XP, com cooldown de 60 segundos por pessoa; cada minuto ouvindo uma faixa em reprodução vale 1 XP. Pausas e bots não contam. Os níveis usam marcos progressivos de `100 × nível²` XP. O progresso fica em `data/music_xp.sqlite3` e é mantido ao reiniciar.

Os comandos são sincronizados no startup somente quando a definição muda; o hash local fica em `data/command_sync_state.json`. Para forçar uma sincronização manual, use `sync_application_commands(force=True)` em uma rotina administrativa do bot.

O arquivo `data/music_xp.sqlite3` é criado localmente para XP, sessões web e fila pendente persistente. A fila é restaurada quando o servidor volta a iniciar uma sessão; a faixa que já estava tocando não é retomada automaticamente. Não inclua `.venv/`, `data/*.sqlite3` ou `data/command_sync_state.json` ao compactar/distribuir o projeto.

Se o YouTube retornar erro de extração no modo FFmpeg, atualize `yt-dlp` com `python -m pip install --upgrade "yt-dlp[default]"` e confirme que Deno está instalado, ou configure Node 22+ com `YTDLP_JS_RUNTIME=node`. Reprodução depende dos serviços e formatos de origem disponíveis. No modo FFmpeg local, o suporte de origem fica limitado ao que o `yt-dlp` conseguir extrair; os links de serviços de catálogo dependem do Lavalink + LavaSrc.

## Lavalink

O projeto inclui `docker-compose.yml` e `application.yml` para Lavalink 4 com os plugins YouTube Source e LavaSrc. O modo é opcional e fica desligado por padrão para preservar uma instalação simples. A imagem usa Python 3.12 slim, roda como usuário sem privilégios e inclui FFmpeg e Deno para a extração de áudio do yt-dlp.

1. Instale e inicie o Docker Desktop.
2. No `.env`, defina `LAVALINK_ENABLED=true` e uma senha forte em `LAVALINK_PASSWORD`.
3. Suba bot e nó com o perfil completo: `docker compose --profile full up -d --build`.
4. Inicie o bot com `python main.py` e confira `/status`.

Para uma instalação menor, sem painel e sem Lavalink, use `docker compose --profile lite up -d --build bot-lite`. Os limites configurados são 300 MB e 1 CPU para o bot; Lavalink recebe 384 MB e 1 CPU, com heap Java de 256 MB. Ajuste `LAVALINK_MEMORY_LIMIT` e `LAVALINK_MAX_HEAP` ao host. São limites declarados, não medições de consumo; Docker não está disponível neste ambiente para medir runtime.

Com Lavalink ativo, a reprodução usa um processo separado, possui reconexão do nó e habilita autoplay e filtros. As fontes Spotify, Apple Music, Deezer e Tidal ficam habilitadas no `application.yml`; preencha as variáveis `LAVASRC_*` no `.env` para buscas, playlists e fontes que exigem credenciais. O bot mantém o fallback FFmpeg quando `LAVALINK_ENABLED=false`. O Docker não é necessário para o modo local.

## Site e painel

O site público fica em `web/index.html`. Para usar os controles reais do player, ative a API web no mesmo processo do bot:

1. Atualize as dependências com `python -m pip install -r requirements.txt`.
2. No `.env`, defina `WEB_ENABLED=true`, `DISCORD_CLIENT_ID` e `DISCORD_CLIENT_SECRET` da aplicação Discord.
3. Gere `WEB_SESSION_SECRET` com `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
4. Cadastre `http://127.0.0.1:8080/auth/discord/callback` como Redirect URI em OAuth2 no Developer Portal.
5. Inicie `python main.py` e abra `http://127.0.0.1:8080/panel`.

O painel usa o login Discord, mostra apenas servidores em que você pode gerenciar o servidor e o bot está presente. Para alterar a reprodução, você também precisa estar no mesmo canal de voz do bot. Em produção, use HTTPS, defina `WEB_BASE_URL` para o domínio público e configure `WEB_HOST` conforme o proxy reverso. O botão de convite do site usa o Application ID público; nunca coloque o token do bot no JavaScript.

O site também disponibiliza `/features`, `/commands`, `/docs`, `/privacy`, `/terms` e `/status` (saúde pública do bot, Lavalink, servidores e players ativos).

Administradores podem configurar o servidor em `/panel`: volume padrão, limite da fila, autoplay, loop, canais permitidos, XP, ranking e logs. Alterações de configuração ficam registradas em uma auditoria por servidor e, quando um canal de logs é configurado, também são publicadas em um embed administrativo no Discord. A camada de planos (`free`, `premium` e `admin`) está preparada, mas não há cobrança nesta versão.

### Monitoramento

Com `WEB_ENABLED=true`, use `GET /healthz` no health check do serviço. Ele retorna `200` quando o bot está pronto e, se Lavalink estiver habilitado, conectado; caso contrário retorna `503`. A rota `GET /metrics` expõe métricas em formato Prometheus, incluindo `ritmo_ready`, `ritmo_guilds`, `ritmo_active_players`, `ritmo_lavalink_connected`, `ritmo_latency_ms` e `ritmo_uptime_seconds`.

### Implantação com Docker Compose

O Compose sobe bot e Lavalink juntos. Copie `.env.example` para `.env`, preencha o token, as credenciais OAuth do painel e uma senha forte para Lavalink, e execute:

```bash
docker compose --profile full up -d --build
```

O serviço do bot espera o health check do Lavalink antes de iniciar; dados e logs ficam em volumes nomeados. Para acompanhar a inicialização, use `docker compose logs -f bot lavalink`.

### Backup

No player do painel, pessoas no canal de voz podem remover uma faixa da fila. Reordenar ou tocar uma faixa específica em seguida exige cargo DJ ou administração do servidor. Alterações concorrentes nas configurações são aplicadas em transações SQLite para evitar que uma solicitação sobrescreva campos modificados por outra.

Crie um backup consistente do SQLite antes de atualizar ou mover o serviço:

```powershell
python scripts/backup_data.py
```

Também é possível definir um destino explícito com `--destination backups/manual.sqlite3`. O backup deve ser copiado para armazenamento externo em produção; a pasta `backups/` não substitui uma estratégia de retenção.
