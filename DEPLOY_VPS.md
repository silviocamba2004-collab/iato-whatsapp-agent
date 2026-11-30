# Pôr o agente IATO no ar 24/7 (VPS gratuita)

Guia directo para Oracle Cloud Always Free, com Ubuntu, Docker e HTTPS automático (Caddy).
Tempo estimado: 45 a 60 minutos.

**Na VPS vão correr estes serviços:**

```
Internet ──443──► Caddy (HTTPS automático) ──► agent :8000 (FastAPI)
                                                  ▲   │
                         (perfil evolution)       │   ▼
                         Evolution API :8080 ◄────┘  SQLite (./data)
                              │
                     Postgres + Redis (sessão do WhatsApp persistente)
```

**Escolha antes de começar:**

| Caminho | Quando usar | `.env` |
|---|---|---|
| **Evolution API** (QR code) | Para começar já. O número é ligado como num WhatsApp Web. Não é oficial e há algum risco de o número ser bloqueado. | `COMPOSE_PROFILES=evolution` · `WHATSAPP_PROVIDER=evolution` |
| **Cloud API da Meta** | Produção oficial, sem risco de bloqueio. Exige configurar a app na Meta (ver README). | `COMPOSE_PROFILES=` · `WHATSAPP_PROVIDER=cloud` |

Pode começar pela Evolution API e mudar mais tarde. Basta trocar estas duas linhas e voltar a subir os contentores.

---

## 1. Criar a instância gratuita na Oracle Cloud

1. Crie conta em **https://www.oracle.com/cloud/free/**. Pede cartão para verificação, mas os recursos *Always Free* não são cobrados.
2. **Escolha bem a *Home Region*: não se muda depois**, e os recursos gratuitos só existem nela.
   - Para Angola, a de menor latência é **South Africa Central (Johannesburg)**.
   - Se lá não houver capacidade ARM, use uma europeia, como Frankfurt ou Madrid.
3. Vá a **Menu ☰ → Compute → Instances → Create instance**:
   - **Name:** `iato-agente`
   - **Image:** clique em *Change image* e escolha **Canonical Ubuntu 24.04**.
   - **Shape:** clique em *Change shape*, escolha **Ampere** e depois **VM.Standard.A1.Flex**, com **2 OCPU e 12 GB de memória**. O limite gratuito é 4 OCPU e 24 GB no total.
     - A alternativa AMD **VM.Standard.E2.1.Micro** tem só 1 GB. Chega para a Cloud API, mas é pouco para Evolution, Postgres e Redis.
   - **Networking:** deixe *Create new virtual cloud network* e *Assign a public IPv4 address* = **Yes**.
   - **SSH keys:** clique em *Generate a key pair for me* e **descarregue a chave privada** (`ssh-key-....key`). Guarde-a bem: sem ela não entra no servidor.
   - **Boot volume:** 50 GB (o padrão) chega. São gratuitos até 200 GB.
4. Clique em **Create** e espere até o estado ficar *Running*. Copie o **Public IP address**.

> **"Out of capacity"?** É comum no ARM.
> - Tente outro *Availability Domain*, ou repita mais tarde.
> - Em alternativa, converta a conta para **Pay As You Go** (*Billing → Upgrade*). Continua sem custos dentro dos limites Always Free, e a Oracle deixa de recuperar instâncias que considere inactivas.

## 2. Abrir as portas na firewall da Oracle (Security List)

1. Abra a instância e, em **Primary VNIC**, clique na **Subnet**.
2. Abra a **Security List** (*Default Security List for ...*) e clique em **Add Ingress Rules**.
3. Adicione estas regras. A porta 22 (SSH) já vem aberta.

| Source CIDR | IP Protocol | Destination Port | Para quê |
|---|---|---|---|
| `0.0.0.0/0` | TCP | `80` | HTTP (validação do certificado) |
| `0.0.0.0/0` | TCP | `443` | HTTPS (webhooks) |
| `0.0.0.0/0` | UDP | `443` | HTTP/3 (opcional) |

## 3. Entrar no servidor

No seu computador (Linux, macOS ou o PowerShell do Windows):

```bash
chmod 600 ~/Downloads/ssh-key-*.key
```

```bash
ssh -i ~/Downloads/ssh-key-*.key ubuntu@<IP_PUBLICO>
```

Todos os comandos a partir daqui correm **no servidor**.

## 4. Firewall do Ubuntu (UFW: 22, 80, 443)

As imagens Ubuntu da Oracle trazem regras `iptables` próprias, que bloqueiam tudo menos a porta 22. Vamos trocá-las pelo UFW.

Actualize o sistema e instale o UFW:

```bash
sudo apt update && sudo apt -y upgrade && sudo apt -y install ufw
```

Abra as portas. **Faça este passo antes de activar o UFW**, ou fica sem acesso por SSH:

```bash
sudo ufw allow 22/tcp && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw allow 443/udp
```

Remova as regras `iptables` que vêm com a imagem da Oracle:

```bash
sudo apt -y purge netfilter-persistent iptables-persistent
```

Active o UFW:

```bash
sudo ufw --force enable
```

Reinicie para limpar as regras antigas da memória:

```bash
sudo reboot
```

Volte a entrar por SSH (passo 3) e confirme:

```bash
sudo ufw status verbose
```

Deve ver 22, 80 e 443 com *ALLOW*.

> O Docker gere as suas próprias regras e não passa pelo UFW. Por isso, o `docker-compose.yml` só publica 80 e 443 para a internet. O agente (8000) e a Evolution API (8080) ficam presos a `127.0.0.1`, inacessíveis de fora.

**Só na instância AMD de 1 GB:** crie 2 GB de swap.

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

## 5. Domínio gratuito (para o HTTPS)

O HTTPS precisa de um nome de domínio. Se não tiver um, use o **DuckDNS**, que é gratuito:

1. Entre em **https://www.duckdns.org** com Google ou GitHub.
2. Crie um subdomínio, por exemplo `iato-agente`. Fica `iato-agente.duckdns.org`.
3. No campo **current ip**, ponha o **IP público** da VPS e clique em *update ip*.

Se tiver domínio próprio, crie um registo **A**, por exemplo `agente.iato.ao`, a apontar para o IP público.

Confirme que o nome já aponta para a VPS. O resultado deve ser o IP público:

```bash
getent hosts iato-agente.duckdns.org
```

## 6. Instalar Docker, Docker Compose e Git

Instala o Docker Engine e o plugin Compose:

```bash
curl -fsSL https://get.docker.com | sudo sh
```

```bash
sudo usermod -aG docker ubuntu && sudo systemctl enable --now docker
```

```bash
sudo apt -y install git jq qrencode unattended-upgrades
```

Saia e volte a entrar por SSH, para o grupo `docker` ter efeito. Depois confirme:

```bash
docker compose version
```

> **Caddy ou Nginx?** O Caddy já vem no `docker-compose.yml` e trata sozinho do certificado HTTPS (Let's Encrypt) e da renovação. Não precisa de instalar Nginx nem Certbot.

## 7. Clonar o projecto (repositório privado)

Crie uma *deploy key*, uma chave só de leitura para este servidor:

```bash
ssh-keygen -t ed25519 -C "iato-vps" -f ~/.ssh/iato_deploy -N ""
```

```bash
cat ~/.ssh/iato_deploy.pub
```

No GitHub, abra o repositório e vá a **Settings → Deploy keys → Add deploy key**. Cole a chave e deixe **sem** permissão de escrita.

```bash
printf 'Host github.com\n  IdentityFile ~/.ssh/iato_deploy\n' >> ~/.ssh/config
```

```bash
git clone git@github.com:<SEU_UTILIZADOR>/iato-whatsapp-agent.git ~/iato-whatsapp-agent
```

```bash
cd ~/iato-whatsapp-agent && mkdir -p data credentials
```

## 8. Configurar o `.env` de produção

```bash
cp .env.example .env
```

Gere segredos aleatórios. Copie os valores impressos para o `.env`:

```bash
for v in ADMIN_TOKEN EVOLUTION_API_KEY EVOLUTION_WEBHOOK_TOKEN POSTGRES_PASSWORD; do echo "$v=$(openssl rand -hex 24)"; done
```

```bash
nano .env
```

Preencha pelo menos:

| Variável | Valor |
|---|---|
| `DOMAIN` | `iato-agente.duckdns.org` (o seu) |
| `ACME_EMAIL` | o seu e-mail |
| `COMPOSE_PROFILES` | `evolution` (ou vazio para a Cloud API) |
| `WHATSAPP_PROVIDER` | `evolution` (ou `cloud`) |
| `EVOLUTION_API_KEY`, `EVOLUTION_WEBHOOK_TOKEN`, `POSTGRES_PASSWORD`, `ADMIN_TOKEN` | os valores gerados acima |
| `EVOLUTION_INSTANCE` | `iato` |
| `ANTHROPIC_API_KEY` | a chave da Anthropic |
| `CALENDAR_PROVIDER` | `google` (ou `local` enquanto não configura) |
| `GOOGLE_CALENDAR_ID`, `GOOGLE_BUSY_CALENDAR_IDS` | IDs das agendas (ver README) |
| `HANDOFF_NOTIFY_NUMBERS` | números da equipa, sem `+` |
| `MEETING_*`, `HUMAN_HOURS` | regras da agenda e horário da equipa |

Não precisa de mexer em `EVOLUTION_API_URL` nem em `DATABASE_PATH`. O `docker-compose.yml` define-os.

Envie a credencial Google **a partir do seu computador**. Este passo só é preciso com `CALENDAR_PROVIDER=google` ou Sheets.

```bash
scp -i ~/Downloads/ssh-key-*.key google-service-account.json ubuntu@<IP_PUBLICO>:~/iato-whatsapp-agent/credentials/
```

De volta ao servidor, proteja os ficheiros. O contentor corre com o UID 1000:

```bash
chmod 600 .env credentials/* 2>/dev/null; sudo chown -R 1000:1000 data credentials
```

## 9. Subir tudo em segundo plano

A primeira vez demora alguns minutos, porque constrói a imagem do agente e descarrega as outras:

```bash
docker compose up -d --build
```

Todos os serviços devem ficar *running*, e o agente *healthy*:

```bash
docker compose ps
```

Teste por HTTPS. O certificado é emitido em segundos, na primeira visita:

```bash
curl -s https://$(grep ^DOMAIN= .env | cut -d= -f2)/health
```

Resposta esperada: `{"ok":true,"db":true,...}`.

Para ver os logs em tempo real (Ctrl+C para sair):

```bash
docker compose logs -f agent
```

## 10. Ligar o WhatsApp

### Opção A: Evolution API (QR code)

O script cria a instância, liga o webhook ao agente e mostra o QR no terminal:

```bash
./scripts/evolution_qr.sh
```

No telemóvel do número da IATO, vá a **WhatsApp → Dispositivos ligados → Ligar dispositivo** e leia o QR. Quando aparecer `✓ WhatsApp ligado`, está pronto.

Se o QR não ficar bem no terminal, use o código de emparelhamento. Ponha o número em formato internacional, sem `+`:

```bash
./scripts/evolution_qr.sh 2449XXXXXXXX
```

Também pode usar o painel da Evolution API pelo browser, através de um túnel SSH a partir do seu computador:

```bash
ssh -i ~/Downloads/ssh-key-*.key -L 8080:127.0.0.1:8080 ubuntu@<IP_PUBLICO>
```

Abra **http://localhost:8080/manager**. A *API Key* é o valor de `EVOLUTION_API_KEY`.

A sessão fica guardada no Postgres e no volume `evolution_instances`. Sobrevive a reinícios dos contentores e do servidor, e não é preciso ler o QR outra vez.

### Opção B: Cloud API da Meta

1. No painel da Meta, vá a **WhatsApp → Configuration → Webhook**:
   - Callback URL: `https://<DOMAIN>/webhook/whatsapp`
   - Verify token: o mesmo valor de `WHATSAPP_VERIFY_TOKEN`
2. Subscreva o campo **messages**.
3. Os restantes passos estão no README, na secção «WhatsApp: opção A».

### Teste final

De outro telemóvel, envie «Olá» para o número da IATO. Ao fim de cerca de 8 s deve chegar a resposta do assistente.

Para confirmar que o WhatsApp está ligado:

```bash
curl -s https://$(grep ^DOMAIN= .env | cut -d= -f2)/health/whatsapp
```

## 11. Monitorização (UptimeRobot, gratuito)

Em **https://uptimerobot.com**, crie dois monitores **HTTP(s)** com intervalo de 5 minutos:

| Monitor | URL | Alerta quando |
|---|---|---|
| IATO · servidor | `https://<DOMAIN>/health` | O servidor, o Caddy ou a base de dados caem |
| IATO · WhatsApp | `https://<DOMAIN>/health/whatsapp` | O número se desliga (devolve 503) |

Configure os alertas por e-mail ou Telegram. Se o segundo monitor disparar, volte a correr `./scripts/evolution_qr.sh`.

## 12. Operação do dia-a-dia

| Tarefa | Comando (na pasta `~/iato-whatsapp-agent`) |
|---|---|
| Actualizar o código | `git pull && docker compose up -d --build` |
| Ver logs | `docker compose logs -f agent` (ou `evolution-api`, `caddy`) |
| Reiniciar o agente | `docker compose restart agent` |
| Parar tudo | `docker compose down` |
| Estado | `docker compose ps` |
| Editar prompt ou base de conhecimento | editar `prompts/*.md`, depois `docker compose up -d --build agent` |

- **Reinício automático:** todos os serviços têm `restart: unless-stopped` e o Docker arranca com o sistema. Voltam sozinhos depois de uma falha ou de um reboot.
- **⚠️ Nunca use `docker compose down -v`.** O `-v` apaga os volumes: a sessão do WhatsApp (obriga a ler o QR outra vez) e os certificados HTTPS.

**Cópias de segurança diárias às 03:00** (CRM e conversas em SQLite, e o Postgres da Evolution).

Crie a pasta:

```bash
mkdir -p ~/backups
```

Abra o crontab:

```bash
crontab -e
```

Acrescente estas duas linhas:

```
0 3 * * * cd ~/iato-whatsapp-agent && docker compose exec -T agent python -c "import sqlite3; s=sqlite3.connect('/app/data/iato_agent.db'); s.backup(sqlite3.connect('/app/data/backup.db'))" && cp data/backup.db ~/backups/iato_$(date +\%F).db && find ~/backups -mtime +14 -delete
15 3 * * * cd ~/iato-whatsapp-agent && docker compose exec -T postgres pg_dump -U evolution evolution | gzip > ~/backups/evolution_$(date +\%F).sql.gz
```

Copie as cópias para fora da VPS de vez em quando, por exemplo com `scp` para o seu computador.

**Actualizações de segurança automáticas do Ubuntu:**

```bash
sudo dpkg-reconfigure -plow unattended-upgrades
```

## 13. Alternativa sem Docker (PM2)

Use este caminho só com a **Cloud API da Meta**: a Evolution API precisa do Docker.

Instale o Python, o Node e o Caddy:

```bash
sudo apt -y install python3-venv nodejs npm caddy && sudo npm install -g pm2
```

Prepare o projecto:

```bash
cd ~/iato-whatsapp-agent && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && mkdir -p data/logs
```

Arranque o agente com o PM2:

```bash
pm2 start ecosystem.config.js && pm2 save
```

Configure o arranque automático. O comando imprime uma linha `sudo env PATH=...`: copie-a e execute-a.

```bash
pm2 startup systemd
```

Configure o Caddy no host, substituindo `<DOMAIN>` pelo seu domínio:

```bash
echo '<DOMAIN> { reverse_proxy 127.0.0.1:8000 }' | sudo tee /etc/caddy/Caddyfile && sudo systemctl reload caddy
```

Para ver os logs:

```bash
pm2 logs iato-agent
```

No `.env`, mude `DATABASE_PATH=./data/iato_agent.db` e `GOOGLE_SERVICE_ACCOUNT_FILE=./credentials/google-service-account.json`.

## 14. Problemas comuns

| Sintoma | Causa provável | Solução |
|---|---|---|
| O `curl https://...` falha ou o certificado não é emitido | A porta 80/443 está fechada, ou o DNS ainda não aponta para a VPS | Reveja os passos 2, 4 e 5. Veja `docker compose logs caddy` |
| `agent` em *restarting* com `PermissionError` | A pasta `data` pertence ao root | `sudo chown -R 1000:1000 data credentials` |
| O QR expira antes de ler | O QR muda a cada ~40 s | Corra o script outra vez, ou use o código de emparelhamento |
| O WhatsApp desliga-se sozinho | O telemóvel ficou muito tempo sem internet, ou a sessão foi terminada no telemóvel | `./scripts/evolution_qr.sh` |
| A Meta não valida o webhook | `WHATSAPP_VERIFY_TOKEN` diferente, ou o HTTPS ainda não está activo | Confirme `https://<DOMAIN>/health` e o token |
| A instância Oracle desapareceu ou parou | Foi recuperada por inactividade (contas *Free Tier*) | Converta para *Pay As You Go* (passo 1) |

## 15. Alternativas gratuitas à Oracle

- **Google Cloud e2-micro (Always Free):** 1 GB de RAM, só em regiões dos EUA (`us-west1`, `us-central1`, `us-east1`). Serve para o modo Cloud API, com swap. É apertado para a Evolution API. Os passos 4 a 12 são iguais, mas abre as portas em *VPC network → Firewall*.
- Plataformas como Render ou Railway nos planos gratuitos adormecem o serviço ou limitam as horas. **Não servem para um agente 24/7.**
