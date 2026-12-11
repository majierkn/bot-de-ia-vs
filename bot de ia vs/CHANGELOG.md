# Changelog

## Evolução V2 — correções transacionais e controle da fila

- Configurações do servidor agora são atualizadas e resetadas em uma transação SQLite, evitando perda de alterações concorrentes; leituras não repetem DDL.
- O player, os comandos `/queue` e a API autenticada do painel suportam remoção de múltiplas posições, reordenação e tocar uma faixa escolhida em seguida. Reordenação e pulo direto exigem DJ ou admin.
- Adicionados testes de concorrência para configurações, operações da fila e validação dos novos payloads; o painel oferece ações de reordenação e reprodução da faixa selecionada.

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

### Fase 4 — execução leve e operação

- Padronizado Python 3.12; imagem Docker multi-stage com usuário sem privilégios, FFmpeg, Deno e health check. O `.dockerignore` remove segredos, dados, caches, logs e arquivos compactados do contexto.
- Compose agora oferece perfil `full` (bot + Lavalink) e `lite` (somente bot), com limites configuráveis de CPU e memória e heap Lavalink de 256 MB por padrão.
- Extraídos os tipos/estado do player para `cogs/player.py`; SQLite usa WAL e espera de lock de 10 segundos, mantendo operações em threads com conexões isoladas.
- Logs gravam em stdout e em arquivo rotativo de até 10 MB com cinco cópias. A inicialização valida variáveis essenciais e informa o que falta sem imprimir segredos.
- O painel limita streams WebSocket por servidor/usuário e reduz a frequência de leitura quando o estado não muda.

### Fase 5 — experiência do painel

- O painel respeita o tema claro/escuro do sistema e mostra o estado da conexão ao vivo; a reconexão usa espera progressiva até 30 segundos.
- A interface mantém layout responsivo, foco visível, mensagens acessíveis e renderização de conteúdo dinâmico via APIs seguras do DOM.

