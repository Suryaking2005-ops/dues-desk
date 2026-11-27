# Dues Recovery (Claude-powered, no AI inside)

Run locally:
  pip install -r requirements.txt
  MCP_SECRET=some-long-random-string BASE_URL=http://localhost:8000 uvicorn server:app --reload
  Inspect MCP:  npx @modelcontextprotocol/inspector  -> http://localhost:8000/mcp/<MCP_SECRET>

Deploy (Render/Railway): start command `uvicorn server:app --host 0.0.0.0 --port $PORT`
  Env: MCP_SECRET, BASE_URL (your https URL), ADMIN_USER, ADMIN_PASS, SESSION_SECRET, DB_PATH (on a persistent disk), SMTP_*
  Cron (daily): python reminders.py

Connect to Claude: Settings -> Connectors -> Add custom connector -> https://<your-url>/mcp/<MCP_SECRET>
