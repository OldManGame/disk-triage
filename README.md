# disk-triage

Interactive, read-only disk usage triage for Windows. It scans the drives you pick with [WizTree](https://diskanalyzer.com), prints a ranked list of where the space is going (per drive), and writes an HTML tree viewer you can expand and collapse. Nothing is deleted or modified.

## Features

- Lists your drives and lets you pick one or several
- Optional admin mode: WizTree reads the NTFS master file table directly, so a scan takes seconds instead of many minutes
- Per-drive ranked report of the biggest folders, with each share measured against its own drive
- Self-contained HTML viewer (and a JSON copy of the tree) that can be opened in your default browser
- Optional Steam integration: tags game folders with your real playtime from the Steam Web API, so you can spot big games you never play
- Python standard library only, no `pip install`

## Requirements

- Windows
- Python 3.8+
- WizTree. If the script can't find it, it asks for a path or offers to download WizTree 4.34 portable and checks that it carries a valid Antibody Software signature.

## Usage

Double-click `run_disk_triage.bat`, or run:

```
python disk_triage.py
```

The script walks you through each step. Output goes to `%USERPROFILE%\disk-triage-output`.

To use an existing WizTree install, set the `WIZTREE_PATH` environment variable to `WizTree64.exe`, or put it in a `wiztree` folder next to the script.

### Steam playtime (optional)

Steam's local files are unreliable for playtime, so the script uses the Steam Web API.

1. Create a key at https://steamcommunity.com/dev/apikey
2. Set it as the user environment variable `STEAM_API_KEY` (the script shows the steps), or paste it when asked
3. Your game library must be public, or the API returns no playtime

## Verifying a download

`SHA256SUMS.txt` lists the SHA-256 of each file. In PowerShell:

```
Get-FileHash disk_triage.py -Algorithm SHA256
```

## Files

| File | Purpose |
| --- | --- |
| `disk_triage.py` | The script |
| `run_disk_triage.bat` | Launcher; tries `py -3`, then `python` |
| `icon.ico` | Icon for a shortcut to the launcher |

## License

GPL-3.0, see [LICENSE](LICENSE).
