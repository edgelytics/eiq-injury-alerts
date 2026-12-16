# EIQ injury alerts
Sends a phone alert (ntfy) when an NBA player averaging 20+ minutes is newly ruled OUT on game day,
with a button that opens the other team's spread on the BetMGM bet slip. Stars (top-2 scorer, 18+ ppg) = $25, others = $10.
Alerts only; nothing is bet automatically. Runs on GitHub Actions nonstop (see .github/workflows/watcher.yml).
Secrets needed: NTFY_TOPIC, ODDSPAPI_API_KEY. Every alert is logged in injury_alerts_log.csv and graded daily in the EIQ tracker.
