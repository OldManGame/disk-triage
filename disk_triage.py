#!/usr/bin/env python3
"""Interactive, read-only disk usage triage for Windows.

Scans the drives you pick with WizTree, prints a short ranked list of where the space is going
(per drive), and writes an interactive HTML tree you can expand and collapse. Optionally tags Steam
game folders with your real playtime from the Steam Web API.

Needs: Windows, Python 3.8+, WizTree (the script offers to download it). Nothing is deleted or modified.
Run:   python disk_triage.py
"""
import base64, csv, ctypes, getpass, html, json, os, re, shutil, string, subprocess, sys, tempfile, time
import urllib.error, urllib.parse, urllib.request, webbrowser, zipfile
from datetime import datetime, timezone
from pathlib import Path

WIZTREE_URL = "https://diskanalyzer.com/files/wiztree_4_34_portable.zip"
WIZTREE_SIGNER = "Antibody Software"
STEAMID64_BASE = 76561197960265728
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = Path.home() / "disk-triage-output"

FAVICON_DATA_URI = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAArUlEQVR42mNgIBN0T1jwHxkz0BvQzQHoFimp6uLFVHfYgDmAWAthuKCiBwWjO2joOIBUi3E5gGyHDJgDiLV4x96TeDHZUTLoHYBuEXp2I9Yhg9cBpFqMywPo6oVEJLHiweMAYoOe2HyM7hBcDoCbN+qAAXfAaC6gVUFEdNAPWgfgqkwIVUa4LB78DiDWIYQsINviQeMAXA6hm8WDxgG4OibEWkiznhHdHTDse8cA3n2MuNsKcl0AAAAASUVORK5CYII="  # pixel-art CD, shown in the browser tab
PROGRESS_INTERVAL_SECONDS = 10
MIN_NODE_BYTES = 50 * 1024 ** 2   # folders below this are folded into their parent's "small" total
TOP_PER_DRIVE = 10
MIN_SHARE = 0.01                  # drop report entries below this share of their drive
EXPAND_SHARE = 0.15               # expand a folder when its largest child holds at least this share of it
MAX_UNIT_SHARE = 0.10             # always expand folders above this share of their drive
MIN_EXPAND_BYTES = 10 * 1024 ** 3


def ask(prompt, default=""):
    suffix = f" [{default}]" if default else ""
    return input(f"{prompt}{suffix}: ").strip() or default


def ask_yes_no(prompt, default_yes):
    answer = input(f"{prompt} [{'Y/n' if default_yes else 'y/N'}]: ").strip().lower()
    return default_yes if not answer else answer.startswith("y")


def human(size):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def status(message):
    print(message, flush=True)


# ---------- drives ----------

def list_drives():
    drive_mask = ctypes.windll.kernel32.GetLogicalDrives()
    drives = []
    for index, letter in enumerate(string.ascii_uppercase):
        root = f"{letter}:{os.sep}"
        fixed_or_removable = (2, 3)
        if not drive_mask & (1 << index) or ctypes.windll.kernel32.GetDriveTypeW(root) not in fixed_or_removable:
            continue
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            continue
        drives.append({"letter": letter, "total": usage.total, "used": usage.used, "free": usage.free})
    return drives


def choose_drives(drives):
    print("\nAvailable drives:")
    for number, drive in enumerate(drives, 1):
        print(f"  {number}. {drive['letter']}:  {human(drive['total'])} total, "
              f"{human(drive['used'])} used, {human(drive['free'])} free")
    while True:
        answer = ask("Drives to scan (numbers separated by commas, or 'all')", "all").lower()
        if answer == "all":
            return drives
        try:
            picks = sorted({int(part) for part in answer.replace(" ", "").split(",") if part})
            if picks and all(1 <= pick <= len(drives) for pick in picks):
                return [drives[pick - 1] for pick in picks]
        except ValueError:
            pass
        print("  Enter numbers from the list, for example: 1,3")


# ---------- WizTree ----------

def find_wiztree():
    candidates = [os.environ.get("WIZTREE_PATH", ""), SCRIPT_DIR / "wiztree" / "WizTree64.exe",
                  shutil.which("WizTree64") or ""]
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(variable)
        if base:
            candidates += [Path(base) / "WizTree" / "WizTree64.exe", Path(base) / "Programs" / "WizTree" / "WizTree64.exe"]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def signature_is_valid(executable):
    command = (f"$sig = Get-AuthenticodeSignature -LiteralPath '{executable}'; "
               "\"$($sig.Status)|$($sig.SignerCertificate.Subject)\"")
    result = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True)
    state, _, subject = result.stdout.strip().partition("|")
    return state == "Valid" and WIZTREE_SIGNER in subject


def ask_for_wiztree_path():
    print("\nWizTree was not found in the usual places. It is the fast disk scanner this tool uses.")
    while True:
        answer = ask("If you already have it, enter the path to WizTree64.exe (or its folder); press Enter to download it instead").strip('"')
        if not answer:
            return None
        candidate = Path(answer)
        candidate = candidate / "WizTree64.exe" if candidate.is_dir() else candidate
        if candidate.is_file():
            return candidate
        print(f"  {candidate} not found.")


def install_wiztree():
    target = SCRIPT_DIR / "wiztree"
    print("WizTree is free for personal use; see its license in the download.")
    if not ask_yes_no(f"Download the official portable build into {target}?", True):
        return None
    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            zip_path = Path(temp_dir) / "wiztree.zip"
            urllib.request.urlretrieve(WIZTREE_URL, zip_path)
            with zipfile.ZipFile(zip_path) as archive:
                archive.extractall(target)
    except (urllib.error.URLError, OSError, zipfile.BadZipFile) as error:
        print(f"Download failed ({error}). Install WizTree yourself from https://diskanalyzer.com, "
              "then set the WIZTREE_PATH environment variable to WizTree64.exe and rerun.")
        return None
    executable = target / "WizTree64.exe"
    if not executable.is_file() or not signature_is_valid(executable):
        shutil.rmtree(target, ignore_errors=True)
        print("The downloaded file failed its digital signature check, so it was deleted.")
        return None
    print("WizTree installed and its signature verified.")
    return executable


def powershell_quote(text):
    return "'" + str(text).replace("'", "''") + "'"


def wait_with_progress(process, label):
    started = time.monotonic()
    while True:
        try:
            process.wait(timeout=PROGRESS_INTERVAL_SECONDS)
            return int(time.monotonic() - started)
        except subprocess.TimeoutExpired:
            status(f"  still {label}... {int(time.monotonic() - started)}s elapsed")


def scan_drives(wiztree, drives, admin, work_dir):
    csv_paths = {drive["letter"]: work_dir / f"{drive['letter']}.csv" for drive in drives}
    for stale_csv in csv_paths.values():
        stale_csv.unlink(missing_ok=True)
    commands = []
    for drive in drives:
        drive_root = f"{drive['letter']}:{os.sep}"
        export_flag = f"/export={csv_paths[drive['letter']]}"
        commands.append([str(wiztree), drive_root, export_flag, "/exportfiles=0", f"/admin={int(admin)}"])
    if admin:
        status("\nScanning in administrator mode: approve the Windows UAC prompt that appears...")
        script = "; ".join("& " + " ".join(powershell_quote(part) for part in command) for command in commands)
        encoded = base64.b64encode(script.encode("utf-16-le")).decode()
        launcher = ("Start-Process powershell.exe -Verb RunAs -Wait -WindowStyle Hidden "
                    f"-ArgumentList '-NoProfile','-EncodedCommand','{encoded}'")
        process = subprocess.Popen(["powershell", "-NoProfile", "-Command", launcher])
        seconds = wait_with_progress(process, "scanning")
        status(f"Scan finished in {seconds}s")
    else:
        for drive, command in zip(drives, commands):
            status(f"\nScanning {drive['letter']}: (no admin mode: this can take many minutes on a large drive)...")
            seconds = wait_with_progress(subprocess.Popen(command), "scanning")
            status(f"  {drive['letter']}: finished in {seconds}s")
    missing = [letter for letter, path in csv_paths.items() if not path.is_file()]
    if missing:
        sys.exit(f"No scan output for {', '.join(missing)}. If you declined the UAC prompt, rerun and answer 'n' to admin mode.")
    return csv_paths


# ---------- tree ----------

def build_tree(csv_path):
    status(f"Parsing {csv_path.name} ({csv_path.stat().st_size / 1024 ** 2:.0f} MB)...")
    nodes, drive_stats = {}, {}
    with open(csv_path, newline="", encoding="utf-8-sig") as handle:
        handle.readline()  # WizTree banner line
        for row in csv.DictReader(handle):
            path = row["File Name"].rstrip("\\")
            if not drive_stats and row.get("USEDSPACE"):
                drive_stats = {key: int(row[key]) for key in ("DRIVECAPACITY", "FREESPACE", "USEDSPACE")}
            nodes[path] = {"name": path.split("\\")[-1] or path, "path": path, "size": int(row["Size"]),
                           "files": int(row["Files"]), "modified": row["Modified"][:10], "children": []}
    status(f"Building tree from {len(nodes):,} folders...")
    roots = []
    for path, node in nodes.items():
        parent_path = path.rsplit("\\", 1)[0] if "\\" in path else None
        if parent_path in nodes and parent_path != path:
            nodes[parent_path]["children"].append(node)
        else:
            roots.append(node)
    root = min(roots, key=lambda node: len(node["path"]))
    prune(root)
    return root, drive_stats


def prune(node):
    kept, small_size, small_count = [], 0, 0
    for child in node["children"]:
        if child["size"] >= MIN_NODE_BYTES:
            prune(child)
            kept.append(child)
        else:
            small_size += child["size"]
            small_count += 1
    kept.sort(key=lambda child: -child["size"])
    node["children"] = kept
    node["loose"] = max(node["size"] - sum(child["size"] for child in kept) - small_size, 0)
    node["small"] = {"count": small_count, "size": small_size}


def combine_roots(roots):
    return {"name": "All drives", "path": "All drives", "size": sum(root["size"] for root in roots),
            "files": sum(root["files"] for root in roots), "modified": max(root["modified"] for root in roots),
            "children": sorted(roots, key=lambda root: -root["size"]), "loose": 0, "small": {"count": 0, "size": 0}}


# ---------- Steam playtime ----------

def read_user_env(name):
    value = os.environ.get(name)
    if value:
        return value
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return ""


def steam_install_path():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except OSError:
        return None


def steam_libraries(steam_path):
    libraries = {steam_path}
    vdf = steam_path / "steamapps" / "libraryfolders.vdf"
    if vdf.is_file():
        text = vdf.read_text(encoding="utf-8", errors="replace")
        libraries |= {Path(raw.replace("\\\\", "\\")) for raw in re.findall(r'"path"\s+"([^"]+)"', text)}
    return sorted(library for library in libraries if (library / "steamapps").is_dir())


def installed_steam_games(steam_path):
    games = {}
    for library in steam_libraries(steam_path):
        for manifest in (library / "steamapps").glob("appmanifest_*.acf"):
            text = manifest.read_text(encoding="utf-8", errors="replace")
            name = re.search(r'"name"\s+"([^"]*)"', text)
            size = re.search(r'"SizeOnDisk"\s+"(\d+)"', text)
            install_dir = re.search(r'"installdir"\s+"([^"]*)"', text)
            if install_dir:
                games[int(manifest.stem.split("_")[1])] = {
                    "name": name.group(1) if name else "?", "gb": int(size.group(1)) / 1024 ** 3 if size else 0,
                    "folder": library / "steamapps" / "common" / install_dir.group(1)}
    return games


def choose_steam_id(steam_path):
    userdata = steam_path / "userdata"
    account_ids = sorted(path.name for path in userdata.iterdir() if path.name.isdigit()) if userdata.is_dir() else []
    if len(account_ids) == 1:
        return STEAMID64_BASE + int(account_ids[0])
    if account_ids:
        print("Steam accounts that have logged in on this PC:")
        for number, account_id in enumerate(account_ids, 1):
            print(f"  {number}. account id {account_id}")
        return STEAMID64_BASE + int(account_ids[int(ask("Which account", "1")) - 1])
    return int(ask("Enter your 17-digit SteamID64 (look it up at https://steamid.io)"))


def get_api_key():
    key = read_user_env("STEAM_API_KEY")
    if key:
        return key
    print("\nSteam playtime comes from the Steam Web API, which needs a free API key:\n"
          "  1. Open https://steamcommunity.com/dev/apikey and log in.\n"
          "  2. Enter any domain name (for example: localhost), accept the terms, and copy the key.\n"
          "  3. Paste it below (input is hidden). It is used only for this run and is not saved.\n"
          "     To skip this prompt next time, run:  setx STEAM_API_KEY \"<your key>\"  then reopen your terminal.\n"
          "The key and your SteamID are sent only to api.steampowered.com.")
    return getpass.getpass("Steam Web API key: ").strip()


def fetch_steam_index():
    """Return {lowercase game folder: playtime info} or None if Steam stats are unavailable."""
    steam_path = steam_install_path()
    if not steam_path or not steam_path.is_dir():
        print("Steam installation not found; skipping Steam stats.")
        return None
    api_key = get_api_key()
    if not api_key:
        print("No API key entered; skipping Steam stats.")
        return None
    query = urllib.parse.urlencode({"key": api_key, "steamid": choose_steam_id(steam_path),
                                    "include_played_free_games": 1, "format": "json"})
    status("Querying the Steam Web API for playtime...")
    try:
        with urllib.request.urlopen(f"https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/?{query}", timeout=30) as response:
            owned = {game["appid"]: game for game in json.load(response).get("response", {}).get("games", [])}
    except (urllib.error.URLError, ValueError) as error:
        print(f"Steam API request failed ({error}); skipping Steam stats. A 401/403 means the key was rejected.")
        return None
    if not owned:
        print("The API returned no games; check the key and your profile's game-details privacy. Skipping Steam stats.")
        return None
    index = {}
    for app_id, game in installed_steam_games(steam_path).items():
        info = owned.get(app_id, {})
        last_played = info.get("rtime_last_played", 0)
        entry = {"name": game["name"], "hours": round(info.get("playtime_forever", 0) / 60, 1), "gb": game["gb"],
                 "last": datetime.fromtimestamp(last_played, timezone.utc).strftime("%Y-%m-%d") if last_played else "never"}
        key = str(game["folder"]).lower()
        existing = index.get(key)
        # Two apps can share one install folder (a game and its starter pack): keep the one that owns the data.
        if not existing or (entry["hours"], entry["gb"]) > (existing["hours"], existing["gb"]):
            index[key] = entry
    return index


def steam_info_for(path, steam_index):
    lowered = path.lower()
    for folder, info in steam_index.items():
        if lowered == folder or lowered.startswith(folder + os.sep):
            return info
    return None


def steam_label(info):
    return f"Steam: {info['name']}, {info['hours']} h, last played {info['last']}"


# ---------- report ----------

def short_list(node, total):
    """Expand a folder only if it is big and either its largest child holds a real share or it is too coarse to report whole."""
    results = []

    def visit(current, depth):
        children = current["children"]
        largest_share = children[0]["size"] / current["size"] if children and current["size"] else 0
        too_coarse = current["size"] / total >= MAX_UNIT_SHARE
        if depth < 8 and children and current["size"] >= MIN_EXPAND_BYTES and (largest_share >= EXPAND_SHARE or too_coarse):
            listed = [child for child in children if child["size"] / total >= MIN_SHARE]
            for child in listed:
                visit(child, depth + 1)
            rest = current["size"] - sum(child["size"] for child in listed)
            if rest / total >= MIN_SHARE:
                results.append({"path": current["path"] + os.sep + "(other items)", "size": rest, "files": None,
                                "modified": current["modified"], "note": "loose files + smaller folders"})
        else:
            results.append({"path": current["path"], "size": current["size"], "files": current["files"],
                            "modified": current["modified"], "note": ""})

    visit(node, 0)
    results = [row for row in results if row["size"] / total >= MIN_SHARE]
    results.sort(key=lambda row: -row["size"])
    return results[:TOP_PER_DRIVE]


def drive_summary(drive_stats):
    if not drive_stats or not drive_stats.get("DRIVECAPACITY"):
        return ""
    capacity, used, free = drive_stats["DRIVECAPACITY"], drive_stats["USEDSPACE"], drive_stats["FREESPACE"]
    return f"  [{human(capacity)} total, {human(used)} used ({100 * used / capacity:.0f}% full), {human(free)} free]"


def print_section(node, drive_stats, steam_index):
    total = node["size"]
    print(f"\n{node['path']}  {human(total)} in {node['files']} files{drive_summary(drive_stats)}")
    for rank, row in enumerate(short_list(node, total), 1):
        files = f"{row['files']} files, " if row["files"] is not None else ""
        info = steam_info_for(row["path"], steam_index) if steam_index else None
        steam_text = f"  <{steam_label(info)}>" if info else ""
        print(f"{rank:>2}. {human(row['size']):>9} {100 * row['size'] / total:5.1f}%  {row['path']}  "
              f"[{files}modified {row['modified']}] {row['note']}{steam_text}")


def print_report(root, single_drive_stats, steam_index):
    if root["name"] == "All drives":
        print(f"\nAll drives: {human(root['size'])} used across {len(root['children'])} drives (percentages are per drive)")
        for drive in root["children"]:
            print_section(drive, drive.get("drive"), steam_index)
    else:
        print_section(root, single_drive_stats, steam_index)


# ---------- viewer ----------

VIEWER_TEMPLATE = """<!DOCTYPE html><html><head><meta charset="utf-8"><link rel="icon" href="__FAVICON__"><title>Disk triage: __TITLE__</title><style>
body{font:13px Consolas,monospace;margin:16px;background:#1b1d21;color:#ddd}
.row{display:flex;align-items:center;gap:8px;padding:1px 0;white-space:nowrap}
.row:hover{background:#2a2d33}.tog{width:14px;cursor:pointer;color:#8ab}.bar{width:120px;height:9px;background:#333;flex:none}
.bar i{display:block;height:100%;background:#4a9}.size{width:80px;text-align:right;flex:none}.pct{width:52px;text-align:right;color:#999;flex:none}
.meta{color:#777}.steam{color:#e9b44c}.kids{margin-left:18px}button{background:#333;color:#ddd;border:1px solid #555;padding:3px 8px;margin-right:6px;cursor:pointer}
input{background:#222;color:#ddd;border:1px solid #555;padding:3px}</style></head><body>
<div><b>__TITLE__</b> <span class="meta" id="sum"></span></div>
<p><button onclick="expandTo(1)">1 level</button><button onclick="expandTo(2)">2 levels</button><button onclick="expandTo(3)">3 levels</button>
<button onclick="expandTo(99)">expand all</button><button onclick="expandTo(0)">collapse all</button>
<input id="find" placeholder="filter by name" oninput="doFind(this.value)"> min % <input id="minpct" size="3" value="0" oninput="redraw()"></p>
<div id="tree"></div><script>
const DATA=__DATA__;const root=DATA.root,total=root.size;
const human=s=>{for(const u of["B","KB","MB","GB","TB"]){if(s<1024||u=="TB")return(u=="B"?s:s.toFixed(1))+" "+u;s/=1024}};
document.getElementById("sum").textContent=(root.name==="All drives"?human(total)+" used across "+root.children.length+" drives":human(total))+" / "+root.files+" files";
let query="";
function matches(n){return!query||n.name.toLowerCase().includes(query)||n.children.some(matches)}
const isCombined=root.name==="All drives";
const driveInfo=n=>n.drive||(n===root&&DATA.drive&&DATA.drive.DRIVECAPACITY?DATA.drive:null);
const driveText=info=>`${human(info.DRIVECAPACITY)} total · ${human(info.USEDSPACE)} used (${(100*info.USEDSPACE/info.DRIVECAPACITY).toFixed(0)}% full) · ${human(info.FREESPACE)} free`;
function metaText(n){
 let info=driveInfo(n);
 if(n===root&&isCombined){const drives=n.children.map(driveInfo);if(drives.every(Boolean))info={DRIVECAPACITY:drives.reduce((a,d)=>a+d.DRIVECAPACITY,0),USEDSPACE:drives.reduce((a,d)=>a+d.USEDSPACE,0),FREESPACE:drives.reduce((a,d)=>a+d.FREESPACE,0)}}
 return (info?driveText(info)+" · ":"")+n.files+" files"+(info?"":" · "+n.modified)}
function render(n,parentEl,level,limit,base){
 if(isCombined&&level===1)base=n.size;
 const minpct=parseFloat(document.getElementById("minpct").value)||0;
 if(!matches(n)||100*n.size/base<minpct)return;
 const wrap=document.createElement("div"),row=document.createElement("div");row.className="row";
 const tog=document.createElement("span");tog.className="tog";tog.textContent=n.children.length?"▸":" ";
 const pct=100*n.size/base;
 row.innerHTML="";row.appendChild(tog);
 row.insertAdjacentHTML("beforeend",`<span class="bar"><i style="width:${Math.min(100,pct)}%"></i></span><span class="size">${human(n.size)}</span><span class="pct">${pct.toFixed(1)}%</span><span>${n.name}</span><span class="meta">${metaText(n)}</span>${n.steam?`<span class="steam">${n.steam}</span>`:""}`);
 row.title=n.path;wrap.appendChild(row);
 const kids=document.createElement("div");kids.className="kids";kids.style.display="none";wrap.appendChild(kids);
 let built=false;
 const open=(depthLeft)=>{if(!built){built=true;for(const c of n.children){render(c,kids,level+1,0,base)}
  if(n.loose>0||n.small.size>0)kids.insertAdjacentHTML("beforeend",`<div class="row meta"><span class="tog"></span><span class="size">${human(n.loose+n.small.size)}</span><span class="pct"></span><span>loose files + ${n.small.count} small folders</span></div>`)}
  kids.style.display="";tog.textContent="▾";
  if(depthLeft>1)for(const el of kids.children)if(el.__open)el.__open(depthLeft-1)};
 const close=()=>{kids.style.display="none";tog.textContent="▸"};
 wrap.__open=open;wrap.__close=close;
 row.onclick=()=>{if(!n.children.length)return;kids.style.display=="none"?open(1):close()};
 parentEl.appendChild(wrap);
 if(limit>0&&n.children.length)open(limit);
}
function redraw(){const t=document.getElementById("tree");t.innerHTML="";render(root,t,0,1,total)}
function expandTo(d){const t=document.getElementById("tree");t.innerHTML="";render(root,t,0,Math.max(d,0),total)}
function doFind(v){query=v.toLowerCase();expandTo(query?99:1)}
expandTo(1);
</script></body></html>"""


def annotate_steam(root, steam_index):
    def walk(node):
        info = steam_info_for(node["path"], steam_index)
        if info and node["path"].lower() in steam_index:
            node["steam"] = steam_label(info)
        for child in node["children"]:
            walk(child)
    walk(root)


def write_viewer(data, title, output_dir):
    page = VIEWER_TEMPLATE.replace("__TITLE__", html.escape(title)).replace("__FAVICON__", FAVICON_DATA_URI)
    page = page.replace("__DATA__", json.dumps(data).replace("</", "<\\/"))
    html_path = output_dir / f"{title}.html"
    html_path.write_text(page, encoding="utf-8")
    return html_path


# ---------- main ----------

def main():
    if sys.platform != "win32":
        sys.exit("This tool uses WizTree and only runs on Windows.")
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    print("Disk triage: finds where your disk space is going. Read-only; nothing is deleted.")

    wiztree = find_wiztree() or ask_for_wiztree_path() or install_wiztree()
    if not wiztree:
        sys.exit("WizTree is required. Install it (https://diskanalyzer.com) or set WIZTREE_PATH to WizTree64.exe, then rerun.")
    drives = choose_drives(list_drives())
    admin = ask_yes_no("Use administrator mode? (much faster: reads the disk index directly; shows one Windows UAC prompt)", True)
    steam_index = fetch_steam_index() if ask_yes_no("Include Steam playtime for installed games?", False) else None
    output_dir = Path(ask("Output folder", str(DEFAULT_OUTPUT_DIR)))
    output_dir.mkdir(parents=True, exist_ok=True)

    # A plain subfolder (not tempfile's restricted one) so files written by the elevated scan stay readable.
    work_dir = output_dir / "scan-work"
    work_dir.mkdir(exist_ok=True)
    try:
        csv_paths = scan_drives(wiztree, drives, admin, work_dir)
        results = [build_tree(csv_paths[drive["letter"]]) for drive in drives]
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    if len(results) == 1:
        root, drive_stats = results[0]
    else:
        for tree_root, tree_stats in results:
            tree_root["drive"] = tree_stats
        root, drive_stats = combine_roots([tree_root for tree_root, _ in results]), {}
    print_report(root, drive_stats, steam_index)

    if steam_index:
        annotate_steam(root, steam_index)
    title = "_".join(drive["letter"] for drive in drives)
    json_path = output_dir / f"{title}.json"
    json_path.write_text(json.dumps({"root": root, "drive": drive_stats}), encoding="utf-8")
    html_path = write_viewer({"root": root, "drive": drive_stats}, title, output_dir)
    print(f"\nSaved: {html_path}\n       {json_path}")
    if ask_yes_no("Open the interactive viewer in your default browser?", True):
        webbrowser.open(html_path.as_uri())


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nCancelled.")
