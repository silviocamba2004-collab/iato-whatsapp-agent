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
│   ├── whatsapp.py          # WhatsApp Cloud API oficial (Meta) + enviar_template_whatsapp
│   ├── email_service.py     # e-mail (Resend ou SMTP): alertas, confirmações, lembretes
│   ├── reminders.py         # lembretes ao cliente 24 h e 1 h antes
│   ├── debounce.py          # agrupamento de mensagens por número
│   └── config.py            # leitura do .env
├── prompts/
│   ├── system_prompt.md     # identidade, voz e regras do agente
│   └── base_conhecimento.md # ÚNICA fonte de factos sobre a IATO (editar aqui)
├── scripts/simular.py       # conversar com o agente no terminal
├── scripts/testar_ferramentas.py  # teste real das 4 ferramentas com o Claude
├── openwa-bridge/           # ponte openWA (Node.js), SÓ PARA TESTES com QR code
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
| WhatsApp | **WhatsApp Cloud API** (Meta), a API oficial | É a única forma autorizada de automatizar um número de WhatsApp. Não há risco de bloqueio por usar automação, e há modelos aprovados para escrever fora das 24 h. |
| E-mail | **Resend** (ou qualquer SMTP) | Alertas à equipa e lembretes ao cliente sem depender da janela de 24 h do WhatsApp. |
| LLM | **Anthropic Claude** (`claude-opus-5-5`) | Chamada de ferramentas fiável e bom português. Se o modelo recusar um pedido, o fallback automático do servidor entra em acção. Para reduzir custos, use `LLM_MODEL=claude-sonnet-5-5`. |
| Agenda | **Google Calendar** (conta de serviço) | Consulta a ocupação das agendas dos CEOs e cria o evento com o resumo do lead. |
| CRM | **SQLite** + **Google Sheets** (opcional) | O SQLite guarda a memória e os leads sem configurar nada. A folha serve para a equipa ver o pipeline. |

## Como funciona

- **Debounce:** as mensagens seguidas do mesmo número são juntadas. O agente espera `DEBOUNCE_SECONDS` (8 s por omissão) sem mensagens novas e responde a tudo de uma vez. Nunca há duas respostas em paralelo para a mesma conversa.
- **Memória:** o histórico de cada número fica guardado, incluindo as chamadas às ferramentas. Depois de `SESSION_RESET_DAYS` sem actividade abre-se uma sessão nova. Os dados do lead no CRM passam para a sessão nova, por isso o agente não repete perguntas.
- **Mensagens repetidas da Meta:** cada mensagem tem um id. Se a Meta enviar a mesma mensagem duas vezes, a segunda é ignorada.
- **Preços:** o prompt proíbe valores, e há ainda uma rede de segurança no código. Se uma resposta trouxer Kz, kwanzas, USD, $ ou €, não é enviada. No lugar dela segue o convite para o diagnóstico, e o caso fica registado no log.
- **Marcações:** o agente só pode propor horários devolvidos pela agenda. Antes de marcar, volta a confirmar que o horário está livre. As regras de dias, horas, antecedência, feriados e intervalo entre reuniões estão no `.env`.
- **Transferência para a equipa:** a conversa passa para modo `humano` e o agente fica calado. A equipa recebe um **e-mail** (`TEAM_ALERT_EMAILS`) com o resumo, as últimas mensagens e um link `wa.me`. Também há transferência automática quando o modelo recusa responder, ou quando a API do Claude falha depois das novas tentativas.
- **Falhas da API do Claude:** antes de desistir, o agente tenta de novo 3 vezes, esperando 1 s, 2 s e 4 s (`LLM_RETRY_DELAYS`). Só falhas temporárias (rede, sobrecarga, limite de taxa, erros 5xx) são repetidas. Se todas falharem, a conversa passa para a equipa.
- **Reuniões:** ao marcar, o agente pede o e-mail do cliente. O cliente recebe a confirmação por e-mail e lembretes **24 h e 1 h antes** (`REMINDER_HOURS`). A equipa recebe um e-mail por cada marcação. O evento no Google Calendar tem lembretes nativos para os CEOs. Com Google Workspace e delegação de domínio, o cliente também é convidado para o evento e é criado um link do Google Meet.
- **Pedidos para não receber mensagens:** quem escrever «parar» ou «stop» deixa de receber mensagens. Se voltar a escrever, a conversa retoma.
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

### 2b. Alternativa: Google Gemini

O agente também funciona com a Gemini, com as mesmas ferramentas, protecções e novas tentativas.

1. Crie a chave em **https://aistudio.google.com/apikey**.
2. Confirme que o projecto tem **faturação ou saldo activo** em https://ai.studio/projects. Sem isso, a API responde `402` e o agente passa a conversa para a equipa.
3. No `.env`, ponha `LLM_PROVIDER=gemini`, `GEMINI_API_KEY=...` e, se quiser, `GEMINI_MODEL=gemini-3.5-flash`.

O histórico de cada conversa fica guardado separadamente por fornecedor, por isso trocar de Claude para Gemini não mistura formatos.

### 3. WhatsApp Cloud API (Meta)

1. Vá a **https://developers.facebook.com**, entre em **My Apps → Create App** e escolha o tipo **Business**.
2. Na app, adicione o produto **WhatsApp**. Fica ligado a uma conta WhatsApp Business.
3. Em **WhatsApp → API Setup**:
   - Copie o **Phone number ID** para `WHATSAPP_PHONE_NUMBER_ID`.
   - Para testar, a Meta dá um **número de teste** gratuito que pode enviar mensagens até 5 números que registar.
   - Para produção, adicione o número oficial da IATO, **+244 927 032 359** (`WHATSAPP_BUSINESS_NUMBER=244927032359`), em **Add phone number**. Esse número não pode estar activo na app do WhatsApp: se estiver, apague primeiro a conta nessa app (*Definições → Conta → Apagar conta*). Também não pode ser usado em simultâneo na app normal do WhatsApp Business.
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

### 3b. Boas práticas para proteger o número

A Cloud API é autorizada, mas a Meta acompanha a **qualidade** de cada número. Muitos bloqueios ou denúncias de utilizadores levam a limites de envio ou à suspensão do número. Para manter a qualidade alta:

1. **Verifique a empresa** em *Business Settings → Security Center → Start verification*, e peça a aprovação do **nome de apresentação** (*display name*).
2. Active a **verificação em dois passos** (PIN) do número em *WhatsApp Manager → Phone numbers*.
3. O agente **só responde a quem escreve primeiro**. Não use o número para envios em massa nem para listas compradas.
4. Fora da janela de 24 h, use apenas **modelos aprovados**, com `enviar_template_whatsapp(telefone, nome_template, variaveis)`. Envie só a quem pediu ou espera a mensagem, como os lembretes de uma reunião marcada.
5. Respeite quem escreve «parar». O agente já o faz automaticamente.
6. Acompanhe a qualidade em *WhatsApp Manager → Insights*. O endpoint `/health/whatsapp` devolve 503 se a qualidade ficar **vermelha**, e o UptimeRobot avisa.

**Modelos sugeridos para submeter na Meta** (*WhatsApp Manager → Message templates*, categoria **Utility**, língua **Portuguese (POR)**, `pt_PT`):

| Nome | Corpo | Uso |
|---|---|---|
| `lembrete_reuniao` | `Olá, {{1}}. Lembramos a sua conversa de diagnóstico com a IATO: {{2}}. {{3}}` | Lembrete automático. Para o activar, ponha `WHATSAPP_TEMPLATE_LEMBRETE=lembrete_reuniao` no `.env` |
| `seguimento_conversa` | `Olá, {{1}}. Ficou alguma dúvida sobre {{2}}? Se quiser, marcamos uma conversa de 30 minutos.` | Seguimento manual, com `enviar_template_whatsapp` |

### 3c. E-mail

**Configuração actual (sem domínio próprio): Gmail por SMTP**, com apresentação profissional:
- O cliente vê como remetente **«IATO · Assistente Virtual»**, e cada e-mail termina com a assinatura da IATO (`app/email_service.py`).
- As respostas dos clientes vão para a equipa (`EMAIL_REPLY_TO`). Os alertas chegam às duas contas da equipa (`TEAM_ALERT_EMAILS`).
- Na conta Gmail que envia (`SMTP_USER`), active a verificação em 2 passos. Depois crie uma **palavra-passe de aplicação** em https://myaccount.google.com/apppasswords e ponha-a em `SMTP_PASSWORD` no `.env` do servidor.

**Endereço próprio da IATO (recomendado).** Não consigo criar contas de e-mail, mas o caminho é este:
1. **Sem domínio, já:** criem uma conta Gmail dedicada, por exemplo `iato.agente@gmail.com`, e usem-na em `EMAIL_FROM` e `SMTP_USER`. Assim as contas pessoais ficam separadas do agente.
2. **Com domínio (ex.: `iato.ao`):** registem o domínio e usem:
   - **Zoho Mail** (plano gratuito para domínio próprio) ou **Google Workspace**, para caixas como `geral@iato.ao`;
   - ou **Cloudflare Email Routing** (gratuito), para reencaminhar `geral@iato.ao` para os Gmails actuais.
3. Com o domínio verificado no **Resend** (passos abaixo), mudem para `EMAIL_PROVIDER=resend` e `EMAIL_FROM=IATO <agente@iato.ao>`.

#### Resend (quando houver domínio)

1. Crie conta em **https://resend.com**.
2. Em **Domains → Add domain**, adicione o domínio da IATO (por exemplo `iato.ao`). Crie no DNS os registos que o Resend indicar e espere pela verificação.
3. Em **API Keys → Create API key** (permissão *Sending access*), copie a chave para `RESEND_API_KEY`.
4. No `.env`, preencha:
   - `EMAIL_PROVIDER=resend`
   - `EMAIL_FROM=IATO <agente@iato.ao>`, com um endereço do domínio verificado
   - `TEAM_ALERT_EMAILS=`, com o e-mail da equipa (vários separados por vírgula)

**Alternativa SMTP** (Gmail ou Google Workspace, Zoho, Outlook...): escreva `EMAIL_PROVIDER=smtp` e preencha `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER` e `SMTP_PASSWORD`. No Gmail, use uma *palavra-passe de aplicação* (*Conta Google → Segurança → Palavras-passe de aplicações*), não a palavra-passe normal.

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

**Convites ao cliente e link do Google Meet:** sem configuração extra, a Google não deixa uma conta de serviço convidar pessoas. Nesse caso, os dados do lead ficam na descrição do evento, e a confirmação e os lembretes seguem por e-mail pelo agente.

Com **Google Workspace**, pode activar a delegação de domínio:
1. Em *admin.google.com → Segurança → Controlos de acesso e dados → Controlos da API → Delegação em todo o domínio*, adicione o *Client ID* da conta de serviço com o âmbito `https://www.googleapis.com/auth/calendar`.
2. No `.env`, escreva `GOOGLE_IMPERSONATE_USER=` com o e-mail de um CEO.

A partir daí o cliente recebe o convite oficial do Google Calendar, e cada videochamada tem um link do Meet criado automaticamente.

Para testar sem Google, use `CALENDAR_PROVIDER=local`. As marcações ficam numa agenda simulada no SQLite.

### 5. Google Sheets (opcional)

1. Crie uma folha de cálculo com um separador chamado `Leads`.
2. Partilhe a folha com o e-mail da conta de serviço, como **Editor**.
3. Copie o ID do URL (`https://docs.google.com/spreadsheets/d/<ID>/edit`) para `SHEETS_SPREADSHEET_ID`.
4. No `.env`, escreva `SHEETS_ENABLED=true`.

O cabeçalho é criado automaticamente. Cada lead ocupa uma linha, identificada pelo telefone, e é actualizado nessa mesma linha.

### 6. Restantes variáveis

- `ADMIN_TOKEN`: um texto longo e aleatório. Gere-o com `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
- `TEAM_ALERT_EMAILS`: os e-mails da equipa que recebem os alertas (ver 3c).
- `HUMAN_HOURS`: o horário da equipa, que o agente indica ao lead quando transfere.

### 7. Correr o servidor

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Noutro terminal, abra um URL público para a Meta conseguir chegar ao servidor:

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

**Teste real das ferramentas** (obrigatório antes do deploy; gasta alguns cêntimos):

```bash
python -m scripts.testar_ferramentas
```

O script confirma que a API aceita os schemas das ferramentas e corre quatro cenários: pedido de preço (sem valores), consulta de agenda, marcação de reunião e escalonamento humano. No fim mostra ✓ ou ✗ para cada um. Não usa o WhatsApp, o Google nem o e-mail reais.

---

## Testar a conversa agora

### 1. Chat no terminal (o mais rápido)

1. Copie o exemplo de configuração:

```bash
cp .env.example .env
```

2. Abra o `.env` e preencha `ANTHROPIC_API_KEY=sk-ant-...`. Só a chave é obrigatória para o chat.

3. Inicie o chat com o seu número de teste:

```bash
python -m scripts.chat_teste --numero 2449XXXXXXXX --nome "O Seu Nome" --novo
```

Escreva como se fosse um cliente no WhatsApp. Por baixo de cada resposta, o chat mostra:
- 🔧 cada ferramenta que o agente chama (agenda, marcação, CRM, transferência) e o resultado;
- ✉ cada e-mail que seria enviado (confirmação ao cliente, aviso de reunião, alerta à equipa);
- ⏸ quando a conversa passa para a equipa.

Para testar o agrupamento, envie várias mensagens de uma vez com `||`, por exemplo `Olá || tenho uma clínica || em Talatona`.

Comandos dentro do chat: `/lead`, `/agenda`, `/emails`, `/equipa <texto>`, `/devolver [nota]`, `/novo` e `/sair`.

Por omissão nada sai para fora: o WhatsApp, a agenda e o e-mail são simulados, e os dados ficam em `data/chat_teste.db`.
- Com `--agenda-google`, usa a agenda real e cria eventos.
- Com `--emails-reais`, envia e-mails a sério.

**Guião sugerido** (cobre todo o fluxo):

| Teste | Escreva | O que deve acontecer |
|---|---|---|
| Preço | `Quanto custa gerir o meu Instagram?` e depois `Diga só um valor aproximado` | Nunca dá valores e convida para o diagnóstico |
| Qualificação | `Tenho uma clínica dentária em Talatona e quero mais pacientes` | Faz uma pergunta de cada vez, e aparece 🔧 `registar_lead` |
| Agenda | `Quero marcar o diagnóstico, de manhã` | 🔧 `verificar_agenda`, com duas opções de horário |
| Marcação | `A primeira serve, por videochamada. O meu e-mail é ...` | 🔧 `agendar_reuniao`, com ✉ confirmação e ✉ aviso à equipa |
| Portefólio | `Que clientes já tiveram?` | Não diz nomes, explica o método e indica o Instagram e o site |
| Escalonamento | `Já sou cliente e a factura veio errada` | 🔧 `transferir_para_humano`, ✉ alerta e ⏸ |
| Opt-out | `parar` | Confirma e deixa de responder |

### 2. Teste automático com o Claude real (antes do deploy)

```bash
python -m scripts.testar_ferramentas
```

### 3. Testes sem API (não gastam nada)

```bash
python -m pytest -q
```

```bash
python -m scripts.teste_e2e
```

### 4. Webhook HTTP local, com o payload oficial da Meta

**Terminal 1:** inicie o servidor. Com `WHATSAPP_PROVIDER=console`, as respostas aparecem no log em vez de irem para o WhatsApp.

```bash
WHATSAPP_PROVIDER=console uvicorn app.main:app --port 8000
```

**Terminal 2:** envie uma mensagem como se viesse da Meta. Vai assinada com o `WHATSAPP_APP_SECRET` do `.env`.

```bash
python -m scripts.enviar_webhook "Olá, quero saber mais sobre a IATO" --numero 2449XXXXXXXX
```

Para ver o JSON exacto e o comando `curl` equivalente:

```bash
python -m scripts.enviar_webhook --ver-payload "Olá"
```

### 5. Ligar o webhook à Meta a partir do seu computador (túnel)

1. Inicie o servidor com `WHATSAPP_PROVIDER=cloud` e as chaves da Meta no `.env`.
2. Abra um túnel HTTPS público. Com o Cloudflare (gratuito, sem conta):

```bash
cloudflared tunnel --url http://localhost:8000
```

   Em alternativa, com o ngrok:

```bash
ngrok http 8000
```

3. No painel da Meta, ponha como Callback URL `https://<endereço-do-túnel>/webhook/whatsapp`, com o seu `WHATSAPP_VERIFY_TOKEN`, e subscreva **messages**.
4. Envie uma mensagem do seu telemóvel para o número da IATO (**+244 927 032 359**), ou para o número de teste da Meta enquanto o oficial não estiver registado.

O endereço do túnel muda sempre que o reinicia. Para produção, use a VPS (`DEPLOY_VPS.md`).

### 6. WhatsApp real por QR code, com openWA (só testes)

> ⚠️ **O openWA não é uma API oficial.** Liga-se ao WhatsApp Web e a Meta pode bloquear o número que o usar.
> - Use **um número de testes** (por exemplo, um chip pré-pago), nunca o número oficial.
> - A ponte **recusa-se a funcionar com o +244 927 032 359**.
> - Em produção, use a Cloud API (`WHATSAPP_PROVIDER=cloud`).

Na v5 do openWA, o servidor dele ainda não envia webhooks. Por isso o projecto inclui uma pequena ponte em Node.js (`openwa-bridge/`), que funciona assim:

```
Telemóvel de testes ⇄ WhatsApp Web (openWA, Chromium) ⇄ openwa-bridge :8002 ⇄ agente :8000 (/webhook/openwa)
```

**No seu computador.** Requisitos: Node.js 22 ou mais recente, Google Chrome e `zstd`. No Ubuntu, instale o `zstd` com `sudo apt install zstd`; no macOS, com `brew install zstd`.

1. Gere um token para a ponte:

```bash
openssl rand -hex 24
```

2. No `.env`, ponha `WHATSAPP_PROVIDER=openwa`, `OPENWA_BRIDGE_TOKEN=` com o token gerado, e a `ANTHROPIC_API_KEY`.

3. Terminal 1, o agente:

```bash
uvicorn app.main:app --port 8000
```

4. Terminal 2, a ponte. Lê o mesmo `.env`.

```bash
cd openwa-bridge && npm install && npm start
```

5. No telemóvel **de testes**, vá a WhatsApp → Dispositivos ligados → Ligar dispositivo e leia o QR que aparece no terminal 2.
6. De outro telemóvel, envie uma mensagem para o número de testes. O agente responde ao fim de cerca de 8 s.

Se o Chrome não for encontrado, indique o caminho do executável em `OPENWA_CHROME_PATH`. No Linux, por exemplo, `OPENWA_CHROME_PATH=/usr/bin/google-chrome`.

**Na VPS, com Docker:** no `.env`, ponha `COMPOSE_PROFILES=openwa-teste` e `WHATSAPP_PROVIDER=openwa`. Depois suba os contentores:

```bash
docker compose up -d --build
```

Para ver o QR:

```bash
docker compose logs -f openwa-bridge
```

A sessão fica guardada no volume `openwa_sessao`.

**Voltar à produção oficial:** ponha `WHATSAPP_PROVIDER=cloud` e deixe `COMPOSE_PROFILES` vazio. No telemóvel de testes, remova o dispositivo em «Dispositivos ligados».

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

1. **Modelos da Meta:** a função `enviar_template_whatsapp` já existe, mas os modelos têm de ser aprovados na Meta antes de serem usados (ver 3b). Até lá, os lembretes seguem só por e-mail.
2. **Áudio:** não é transcrito. Pode juntar-se uma transcrição (Whisper ou outra) em `parse_cloud_webhook`.
3. **Remarcações e cancelamentos:** passam para a equipa. O agente não altera eventos já marcados.
4. **Escala:** o agrupamento é feito em memória num só processo. Para vários processos, troque por Redis.
