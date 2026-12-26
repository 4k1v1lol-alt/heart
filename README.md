# <3

A Discord selfbot with a desktop menu. Run the same commands from chat (default prefix `.`) or from the app.

**Selfbots break Discord's Terms of Service and can get the account banned. Use an alt.**

## Run from source
    pip install -r requirements.txt
    python lyly.py

## Updating
Settings > Updates > Check for updates. The app reads the latest GitHub release of the repo set in Settings and installs `Heart.zip` over itself. Your `lyly.json` and `scripts/` are kept.

## Publishing a new version
1. Bump `VERSION` in `lyly.py`.
2. Run `.\release.ps1` (needs the GitHub CLI, `gh auth login` once).
