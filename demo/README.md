# Demo mode

Serves the kiosk UI with a bundled demo dataset (`data/`) built from real match shapes but with every player name replaced by a fictional one and every platform ID and match GUID replaced. Use it to try the UI or to regenerate README screenshots without exposing real players.

```bash
python3 demo/serve_demo.py            # http://127.0.0.1:8096/kiosk?nocursor=1&view=live
```

Add `&demo_live=1` to show the Live tab as if the latest demo match were in progress. The demo never connects to Rocket League or reads your match data.
