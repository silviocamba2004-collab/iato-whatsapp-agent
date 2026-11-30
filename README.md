# IATO · Agente de WhatsApp

O assistente virtual da IATO no WhatsApp. Faz quatro coisas:
- responde a leads;
- percebe o negócio e o momento de cada um;
- trata pedidos de preço **sem nunca divulgar valores**;
- marca a conversa de diagnóstico com os CEOs.

Regista tudo no CRM e passa para a equipa quando é preciso.

```
Lead (WhatsApp) ──► Webhook ──► Debounce (agrupa mensagens seguidas) ──► Agente (Claude + ferramentas)
                                                                            │
          ┌───────────────────────┬───────────────────────┬─────────────────┴─────────┐
   verificar_agenda        agendar_reuniao           registar_lead          transferir_para_humano
   (Google Calendar)       (Google Calendar)       (SQLite + Sheets)     (pausa o agente + alerta a equipa)
```

## Estrutura

```
iato-whatsapp-agent/
├── app/
│   ├── main.py              # FastAPI: webhooks, debounce, endpoints /admin
│   ├── agent.py             # ciclo Claude + ferramentas, memória, bloqueio de preços
│   ├── tools.py             # as 4 ferramentas (definições + execução)
│   ├── calendar_service.py  # horários livres e marcação (Google ou local)
│   ├── db.py                # SQLite: memória, leads, transcrição, transferências
│   ├── sheets.py            # sincronização opcional com Google Sheets
│   ├── whatsapp.py          # Cloud API (Meta), Evolution API, consola
│   ├── debounce.py          # agrupamento de mensagens por número
│   └── config.py            # leitura do .env
├── prompts/
│   ├── system_prompt.md     # identidade, voz e regras do agente
│   └── base_conhecimento.md # ÚNICA fonte de factos sobre a IATO (editar aqui)
├── scripts/simular.py       # conversar com o agente no terminal
├── tests/test_agent.py      # testes com Claude simulado (não gastam API)
├── .env.example
├── requirements.txt      # produção
├── requirements-dev.txt  # + testes
├── Dockerfile · docker-compose.yml · Caddyfile · ecosystem.config.js
└── DEPLOY_VPS.md          # guia para pôr no ar 24/7
```

## Escolhas técnicas

| Peça | Escolha | Porquê |
|---|---|---|
| WhatsApp | **WhatsApp Cloud API** (Meta) | É oficial, não há risco de bloqueio do número e tem modelos de mensagem aprovados. A **Evolution API** também é suportada (`WHATSAPP_PROVIDER=evolution`): é mais rápida para testar, mas não é oficial e o número pode ser bloqueado. |
| LLM | **Anthropic Claude** (`claude-opus-5-5`) | Chamada de ferramentas fiável e bom português. Se o modelo recusar um pedido, o fallback automático do servidor entra em acção. Para reduzir custos, use `LLM_MODEL=claude-sonnet-5-5`. |
| Agenda | **Google Calendar** (conta de serviço) | Consulta a ocupação das agendas dos CEOs e cria o evento com o resumo do lead. |
| CRM | **SQLite** + **Google Sheets** (opcional) | O SQLite guarda a memória e os leads sem configurar nada. A folha serve para a equipa ver o pipeline. |

## Como funciona

- **Debounce:** as mensagens seguidas do mesmo número são juntadas. O agente espera `DEBOUNCE_SECONDS` (8 s por omissão) sem mensagens novas e responde a tudo de uma vez. Nunca há duas respostas em paralelo para a mesma conversa.
- **Memória:** o histórico de cada número fica guardado, incluindo as chamadas às ferramentas. Depois de `SESSION_RESET_DAYS` sem actividade abre-se uma sessão nova. Os dados do lead no CRM passam para a sessão nova, por isso o agente não repete perguntas.
- **Mensagens repetidas da Meta:** cada mensagem tem um id. Se a Meta enviar a mesma mensagem duas vezes, a segunda é ignorada.
- **Preços:** o prompt proíbe valores, e há ainda uma rede de segurança no código. Se uma resposta trouxer Kz, kwanzas, USD, $ ou €, não é enviada. No lugar dela segue o convite para o diagnóstico, e o caso fica registado no log.
- **Marcações:** o agente só pode propor horários devolvidos pela agenda. Antes de marcar, volta a confirmar que o horário está livre. As regras de dias, horas, antecedência, feriados e intervalo entre reuniões estão no `.env`.
- **Transferência para a equipa:** a conversa passa para modo `humano` e o agente fica calado. Os números em `HANDOFF_NOTIFY_NUMBERS` recebem um alerta com o resumo. Também há transferência automática quando a API falha ou o modelo recusa responder.
- **Áudios e imagens:** o agente pede com simpatia que a pessoa escreva, porque por agora só lê texto.

---

## Instalação passo a passo

### 1. Pré-requisitos

- Python 3.11 ou mais recente.
- Para receber webhooks no computador, um túnel público, por exemplo [ngrok](https://ngrok.com/download).

```bash
cd iato-whatsapp-agent
```

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

No Windows: `.venv\Scripts\activate`.

```bash
pip install -r requirements-dev.txt
```

```bash
cp .env.example .env
```

### 2. Chave do Claude (Anthropic)

1. Entre em **https://console.anthropic.com** e crie uma conta.
2. Em **Settings → Billing**, adicione créditos.
3. Em **Settings → API Keys**, clique em **Create Key** e copie a chave (começa por `sk-ant-`).
4. No `.env`, escreva `ANTHROPIC_API_KEY=sk-ant-...`.

### 3. WhatsApp: opção A, Cloud API da Meta (recomendada)

1. Vá a **https://developers.facebook.com**, entre em **My Apps → Create App** e escolha o tipo **Business**.
2. Na app, adicione o produto **WhatsApp**. Fica ligado a uma conta WhatsApp Business.
3. Em **WhatsApp → API Setup**:
   - Copie o **Phone number ID** para `WHATSAPP_PHONE_NUMBER_ID`.
   - Adicione o número real da IATO em **Add phone number**. Esse número deixa de poder ser usado na app normal do WhatsApp Business.
4. **Token permanente** (o token temporário desta página expira em 24 h):
   1. Vá a **https://business.facebook.com → Definições → Utilizadores do sistema**.
   2. Crie um utilizador do tipo *Admin*.
   3. Atribua-lhe a app e a conta WhatsApp.
   4. Clique em **Gerar token** com as permissões `whatsapp_business_messaging` e `whatsapp_business_management`.
   5. Copie o token para `WHATSAPP_ACCESS_TOKEN`.
5. **App secret:** em **App settings → Basic**, copie o **App secret** para `WHATSAPP_APP_SECRET`. Serve para validar que os webhooks vêm mesmo da Meta.
6. **Verify token:** escreva no `.env` um texto à sua escolha em `WHATSAPP_VERIFY_TOKEN`.
7. **Webhook:** faça este passo com o servidor a correr (passo 7).
   1. Em **WhatsApp → Configuration → Webhook → Edit**, ponha como *Callback URL* `https://<o-seu-dominio>/webhook/whatsapp`.
   2. Como *Verify token*, use o mesmo texto de `WHATSAPP_VERIFY_TOKEN`.
   3. Clique em **Verify and save**.
   4. Em **Webhook fields**, subscreva **messages**.
8. No `.env`, escreva `WHATSAPP_PROVIDER=cloud`.

### 3. WhatsApp: opção B, Evolution API (testes rápidos, não oficial)

1. Instale a Evolution API seguindo **https://doc.evolution-api.com**. Normalmente usa-se Docker, com uma `AUTHENTICATION_API_KEY` à sua escolha.
2. Crie uma instância chamada `iato` e leia o QR code com o telemóvel do número.
3. Configure o webhook da instância:
   - URL: `https://<o-seu-dominio>/webhook/evolution?token=<EVOLUTION_WEBHOOK_TOKEN>`
   - Evento: `MESSAGES_UPSERT`
4. Preencha no `.env`:
   - `WHATSAPP_PROVIDER=evolution`
   - `EVOLUTION_API_URL`
   - `EVOLUTION_API_KEY`
   - `EVOLUTION_INSTANCE`
   - `EVOLUTION_WEBHOOK_TOKEN`

### 4. Google Calendar

1. Vá a **https://console.cloud.google.com** e crie um projecto, por exemplo `iato-agente`.
2. Em **APIs e serviços → Biblioteca**, active a **Google Calendar API**. Active também a **Google Sheets API** se for usar a folha.
3. Em **IAM e administração → Contas de serviço → Criar conta de serviço**, dê-lhe um nome, por exemplo `iato-whatsapp`, e termine sem atribuir funções.
4. Abra a conta, vá a **Chaves → Adicionar chave → JSON** e guarde o ficheiro em `credentials/google-service-account.json`.
5. Copie o **e-mail da conta de serviço**, que tem a forma `...@...iam.gserviceaccount.com`.
6. No Google Calendar dos CEOs, abra **Definições da agenda → Partilhar com pessoas específicas** e partilhe:
   - A agenda onde os diagnósticos são criados, com a permissão **Fazer alterações nos eventos**.
   - As agendas que só servem para ver a ocupação (por exemplo a de cada CEO), com a permissão **Ver apenas livre/ocupado**.
7. Em **Definições da agenda → Integrar agenda**, copie o **ID da agenda**:
   - `GOOGLE_CALENDAR_ID`: a agenda onde se criam os eventos.
   - `GOOGLE_BUSY_CALENDAR_IDS`: as agendas a consultar, separadas por vírgula.
8. Ajuste as regras em `MEETING_*`: dias, horas, feriados, link de videochamada e morada.

A conta de serviço não envia convites aos leads. Os dados do lead ficam na descrição do evento e a confirmação segue pelo WhatsApp.

Para testar sem Google, use `CALENDAR_PROVIDER=local`. As marcações ficam numa agenda simulada no SQLite.

### 5. Google Sheets (opcional)

1. Crie uma folha de cálculo com um separador chamado `Leads`.
2. Partilhe a folha com o e-mail da conta de serviço, como **Editor**.
3. Copie o ID do URL (`https://docs.google.com/spreadsheets/d/<ID>/edit`) para `SHEETS_SPREADSHEET_ID`.
4. No `.env`, escreva `SHEETS_ENABLED=true`.

O cabeçalho é criado automaticamente. Cada lead ocupa uma linha, identificada pelo telefone, e é actualizado nessa mesma linha.

### 6. Restantes variáveis

- `ADMIN_TOKEN`: um texto longo e aleatório. Gere-o com `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
- `HANDOFF_NOTIFY_NUMBERS`: os números da equipa que recebem os alertas, em formato internacional sem `+`, por exemplo `2449XXXXXXXX`.
- `HUMAN_HOURS`: o horário da equipa, que o agente indica ao lead quando transfere.

### 7. Correr o servidor

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Noutro terminal, abra um URL público para a Meta ou a Evolution API conseguirem chegar ao servidor:

```bash
ngrok http 8000
```

Use o URL `https://....ngrok-free.app` no webhook (passo 3). Para confirmar que o servidor está a funcionar, abra `http://localhost:8000/health`.

> Use **um só processo** (sem `--workers`). O agrupamento de mensagens funciona em memória.

### 8. Testar

Testes automáticos. Não precisam de chaves e não gastam API:

```bash
python -m pytest -q
```

Conversa real com o Claude no terminal, sem WhatsApp:

```bash
python -m scripts.simular
```

Dentro da simulação há três comandos: `/lead` mostra o registo no CRM, `/reset` apaga a conversa e `/sair` termina.

---

## Administração

Todos os pedidos levam o cabeçalho `Authorization: Bearer <ADMIN_TOKEN>`.

| Pedido | Para quê |
|---|---|
| `GET /admin/leads` | Lista de leads (CRM) |
| `GET /admin/transferencias` | Transferências por resolver |
| `GET /admin/conversas/{telefone}` | Modo actual, lead e transcrição |
| `POST /admin/conversas/{telefone}/assumir` | A equipa assume a conversa e o agente fica calado |
| `POST /admin/conversas/{telefone}/enviar` `{"texto": "..."}` | Enviar uma mensagem como equipa |
| `POST /admin/conversas/{telefone}/devolver` `{"nota": "..."}` | Devolver a conversa ao agente, com uma nota de contexto opcional |

Exemplo, para devolver uma conversa ao agente depois de a equipa tratar do assunto:

```bash
curl -X POST http://localhost:8000/admin/conversas/2449XXXXXXXX/devolver -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" -d '{"nota": "Proposta enviada a 30/11; lead vai decidir até sexta."}'
```

## Afinar o agente

- **Voz e regras:** `prompts/system_prompt.md`.
- **Factos sobre a IATO:** `prompts/base_conhecimento.md`. O agente só afirma o que lá está. As linhas marcadas `[CONFIRMAR]` contam como desconhecidas, por isso preencha-as.
- Reinicie o servidor depois de editar estes ficheiros.

## Limitações conhecidas e próximos passos

1. **Janela de 24 h (Cloud API):** só se pode escrever livremente até 24 h depois da última mensagem do lead. O lembrete na véspera da reunião e os seguimentos precisam de **modelos aprovados pela Meta**. Ainda não estão implementados.
2. **Alertas à equipa:** pela Cloud API, o alerta só chega se a pessoa da equipa tiver escrito ao número da IATO nas últimas 24 h. Em alternativa, use um modelo aprovado, ou troque por e-mail ou Slack em `transferir_para_humano` (`app/tools.py`).
3. **Áudio:** não é transcrito. Pode juntar-se uma transcrição (Whisper ou outra) em `parse_*_webhook`.
4. **Falha da API do Claude:** um erro transitório também passa a conversa para a equipa. É a opção mais segura, mas pode gerar alertas a mais quando há falhas na API.
5. **Escala:** o agrupamento é feito em memória num só processo. Para vários processos, troque por Redis.
