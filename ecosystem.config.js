// PM2 — alternativa ao Docker (servidor sem contentores).
//
//   pm2 start ecosystem.config.js
//   pm2 save && pm2 startup     # arranca sozinho depois de reiniciar o servidor
//
// Requer o ambiente virtual em .venv (python3 -m venv .venv && .venv/bin/pip install -r requirements.txt)
module.exports = {
  apps: [
    {
      name: "iato-agent",
      cwd: __dirname,
      script: ".venv/bin/uvicorn",
      args: "app.main:app --host 127.0.0.1 --port 8000 --proxy-headers",
      interpreter: "none",
      instances: 1,          // um só processo: o debounce vive em memória
      exec_mode: "fork",
      autorestart: true,
      max_restarts: 50,
      min_uptime: "10s",
      restart_delay: 3000,
      exp_backoff_restart_delay: 2000,
      max_memory_restart: "400M",
      kill_timeout: 15000,   // tempo para terminar lotes em curso
      time: true,
      out_file: "./data/logs/agent.out.log",
      error_file: "./data/logs/agent.err.log",
      env: {
        PYTHONUNBUFFERED: "1",
      },
    },
  ],
};
