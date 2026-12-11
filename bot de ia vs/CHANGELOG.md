# Changelog

## 2026-12-11

### Fase 1 — dashboard e permissões

- Centralizada a resolução de acesso em níveis `none`, `member` e `admin`, consultando o membro do Discord e os cargos administrativos configurados.
- Sessões de login deixaram de confiar na lista de permissões recebida no OAuth; Manage Guild está desligado por padrão e pode ser habilitado pela constante `ALLOW_MANAGE_GUILD_ADMIN`.
- Settings e auditoria exigem admin; o player continua disponível a membros do servidor. O WebSocket valida origem, associação e sessão ativa, e fecha com 4403 quando o acesso ao servidor é revogado.
- Adicionadas proteções CSRF, limites de taxa para settings e controles, e ocultação das seções administrativas no painel.

### Fase 2 — comandos do Discord

- Mantidos os 25 subcomandos de `/music` e criados atalhos `/play`, `/queue`, `/playlist` e `/music-admin`.
- Adicionados autocomplete de busca, playlist e favoritos, traduções en-US, respostas globais de erro e `/sync-commands` para o proprietário do bot.
- Aplicados canal de comando, cargo DJ e limites de fila também aos novos atalhos.

### Fase 3 — estabilidade

- O SQLite tornou-se a fonte única de verdade para sessões do dashboard; cada requisição lê a sessão persistida, e logout/expiração invalida sessões também no WebSocket.
- O unload do cog aguarda as tarefas dos players terminarem; a remoção do bot do servidor ou do canal de voz persiste a fila e encerra a sessão do player.
