# superchoquebot

Bot de Telegram pessoal: baixa vídeo do X/Twitter e YouTube Shorts, mantém um feed de podcast privado
por usuário e tem painel de admin (usuários, permissões, métricas, custos, sistema, canal).

## Estrutura

| Arquivo | O quê |
|---|---|
| `bot.py` | ponto de entrada: registra handlers, menu de comandos, tarefas de fundo |
| `config.py` | variáveis de ambiente |
| `handlers.py` | /start, /ajuda, links do X/Shorts, modo inline |
| `downloader.py` | yt-dlp, compressão ffmpeg, cache de vídeo (file_id) |
| `feedui.py` | /feed do usuário: episódios (renomear, fixar, apagar, otimizar) |
| `podcast.py` | feed RSS (servidor HTTP), otimização/corte de áudio, prazo, 🔒 1 aparelho |
| `admin.py` | painel /admin, pedidos de acesso, alerta de spam, canal de disparo |
| `users.py` | usuários, permissões e configurações (users.json) |
| `stats.py` | métricas por usuário, spam, custos |
| `monitor.py` | CPU/RAM/disco com alerta |
| `jobs.py` | relatório semanal e heartbeat externo |
| `jobq.py` | fila persistente: tarefa interrompida por deploy é retomada |
| `backup.py` | backup diário do /data pro admin no Telegram, /backup e /restaurar |
| `web.py` | painel web do admin em /admin (login por link do /web) |
| `start.sh` | sobe o Local Bot API Server (se configurado) e o bot |

Dados ficam no volume `/data`.

## Deploy

Automático: merge de PR na `main` → GitHub Actions roda os testes → `flyctl deploy`
(precisa do secret `FLY_API_TOKEN` no repo, gerado com `fly tokens create deploy -a superchoquebot`).

Manual, se precisar: `fly deploy` (ou duplo clique no `deploy.cmd` no Windows).

Secrets: `TELEGRAM_TOKEN`, opcionais `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` (arquivos de até 2 GB),
`X_COOKIES`, `YT_COOKIES`, `HEARTBEAT_URL`.

## Painel web

Manda `/web` pro bot: vem um link de uso único (10 min) que loga por 7 dias em
`https://superchoquebot.fly.dev/admin`. Visão geral com gráfico de 30 dias, usuários (aprovar, permissões, cota),
feeds (prazo, 🔒, link novo), custos e sistema.

## Backup

Todo dia às 4h o bot manda um `.tar.gz` com os dados (usuários, métricas, feeds, configurações) pro admin.
`/backup` gera na hora. Pra restaurar: responde a mensagem do backup com `/restaurar`.
Os áudios dos feeds não vão no backup; esses ficam nos snapshots diários do volume (`fly volumes snapshots list <id>`).

## 📝 Resumo dos podcasts (opcional)

Com os secrets abaixo, todo episódio novo é transcrito e resumido (resumo + tópicos + capítulos aproximados
na descrição do feed e no chat), e no `/feed` → episódio dá pra tocar em **❓ Perguntar**:

```bash
fly secrets set TRANSCRIBE_API_KEY=...   # Groq (padrão) ou outra API de Whisper compatível com OpenAI
fly secrets set ANTHROPIC_API_KEY=...    # opcional: resumo/perguntas com Claude (senão usa o LLM do Groq)
```

Cada pessoa pode desligar o resumo automático no `/ajustes`.

## Modo inline

Uma vez no @BotFather: `/setinline` → escolhe o bot → texto de exemplo (ex.: "link do X ou Shorts").
Depois, em qualquer conversa: `@superchoquebot <link>`.

## Aviso de bot fora do ar

1. Cria um check em https://healthchecks.io (período 1 min, tolerância 5 min) e liga a integração de Telegram.
2. `fly secrets set HEARTBEAT_URL=https://hc-ping.com/<uuid>`

## Ambiente de dev + testes (um comando)

```bash
./setup.sh        # Git Bash / MSYS2 / Linux / macOS
.\setup.ps1       # PowerShell
```

Cria o `.venv` (não mexe no Python do sistema), instala tudo, roda lint e testes.


