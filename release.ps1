# Builds the app, zips it and publishes a GitHub release. Bump VERSION in lyly.py first.
$ErrorActionPreference = "Stop"
$gh = (Get-Command gh -ErrorAction SilentlyContinue).Source; if (-not $gh) { $gh = "C:\Program Files\GitHub CLI\gh.exe" }
$v = (Select-String -Path lyly.py -Pattern '^VERSION = "(.+)"').Matches[0].Groups[1].Value
python -m PyInstaller --onedir --noconsole --name Heart --icon lyly.ico --add-data "lyly.png;." --add-data "ui.html;." --distpath out --workpath build -y lyly.py
Remove-Item Heart.zip -ErrorAction SilentlyContinue
Compress-Archive -Path out\Heart\* -DestinationPath Heart.zip   # zip root = Heart.exe + _internal, which the updater expects
& $gh release create "v$v" Heart.zip --title "v$v" --notes "Heart v$v"
