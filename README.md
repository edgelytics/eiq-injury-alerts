# EIQ injury alerts
Sends a phone alert (ntfy) when an NBA team's top-2 scorer (18+ ppg) is newly ruled OUT on game day,
with a button that opens the other team's spread on the BetMGM bet slip. Alerts only; nothing is bet automatically.
Runs on GitHub Actions nonstop (see .github/workflows/watcher.yml). Secrets needed: NTFY_TOPIC, ODDSPAPI_API_KEY.
