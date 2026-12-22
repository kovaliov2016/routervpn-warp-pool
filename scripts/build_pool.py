#!/usr/bin/env python3
"""WARP pool builder for RouterVPN.

Runs on GitHub Actions (or locally).  Every run:
  1. downloads warpscout (https://github.com/vernette/warpscout) if needed;
  2. registers/rotates a free Cloudflare WARP key via the public WARP API;
  3. scans WARP/AmneziaWG endpoints for the requested countries and measures
     tunnel ping, loss and download speed;
  4. writes pool.json - the best endpoints per country with ready-to-import
     AmneziaWG configs.

No accounts, no paid services.  Everything goes through the official
Cloudflare WARP API and warpscout.
"""
import io
import json
import os
import platform
import re
import subprocess
import sys
import tarfile
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACCOUNT = os.environ.get("ACCOUNT_FILE", os.path.join(HERE, "account.json"))
POOL = os.path.join(HERE, "pool.json")
WS_DIR = os.environ.get("WS_DIR", "/tmp/warpscout")
WS = os.path.join(WS_DIR, "warpscout")
REPORT = os.path.join(WS_DIR, "report.txt")
CONF = os.path.join(WS_DIR, "best.conf")

# ISO2 countries: RU + Europe + Latin America.
COUNTRIES = os.environ.get("COUNTRIES", "RU,DE,NL,FR,GB,PL,SE,FI,EE,LV,LT,ES,IT,RO,CZ,AT,CH,BE,DK,NO,IE,PT,HU,BG,GR,SK,SI,HR,RS,UA,MD,BR,MX,AR,CL,CO,PE,UY,EC,PA,CR")
SAMPLE = os.environ.get("SAMPLE", "2")
TIMEOUT = os.environ.get("TIMEOUT", "2")
TOP_N = int(os.environ.get("TOP_N", "3"))
MIN_MBPS = float(os.environ.get("MIN_MBPS", "0"))

COUNTRY_NAMES = {
    "RU": "Россия", "DE": "Германия", "NL": "Нидерланды", "FR": "Франция",
    "GB": "Великобритания", "PL": "Польша", "SE": "Швеция", "FI": "Финляндия",
    "EE": "Эстония", "LV": "Латвия", "LT": "Литва", "ES": "Испания",
    "IT": "Италия", "RO": "Румыния", "CZ": "Чехия", "AT": "Австрия",
    "CH": "Швейцария", "BE": "Бельгия", "DK": "Дания", "NO": "Норвегия",
    "IE": "Ирландия", "PT": "Португалия", "HU": "Венгрия", "BG": "Болгария",
    "GR": "Греция", "SK": "Словакия", "SI": "Словения", "HR": "Хорватия",
    "RS": "Сербия", "UA": "Украина", "MD": "Молдова", "BR": "Бразилия",
    "MX": "Мексика", "AR": "Аргентина", "CL": "Чили", "CO": "Колумбия",
    "PE": "Перу", "UY": "Уругвай", "EC": "Эквадор", "PA": "Панама",
    "CR": "Коста-Рика",
}


def log(*a):
    print(*a, flush=True)


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "routervpn-warp-pool"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def ensure_warpscout():
    if os.path.isfile(WS) and os.access(WS, os.X_OK):
        return
    os.makedirs(WS_DIR, exist_ok=True)
    if os.environ.get("WARPSCOUT_URL"):
        url = os.environ["WARPSCOUT_URL"]
    else:
        data = json.loads(http_get(
            "https://api.github.com/repos/vernette/warpscout/releases/latest"))
        mach = platform.machine().lower()
        if sys.platform == "darwin":
            arch = "darwin_arm64" if mach in ("arm64", "aarch64") else "darwin_amd64"
        elif mach in ("arm64", "aarch64"):
            arch = "linux_arm64"
        else:
            arch = "linux_amd64"
        assets = [a for a in data["assets"] if arch in a["name"]]
        if not assets:
            sys.exit("warpscout asset for %s not found" % arch)
        url = assets[0]["browser_download_url"]
    log("downloading warpscout:", url)
    blob = http_get(url, timeout=120)
    if url.endswith(".zip"):
        import zipfile
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            z.extractall(WS_DIR)
    else:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
            t.extractall(WS_DIR)
    for root, _dirs, files in os.walk(WS_DIR):
        for f in files:
            if f == "warpscout":
                os.chmod(os.path.join(root, f), 0o755)
                globals()["WS"] = os.path.join(root, f)
    if not (os.path.isfile(WS) and os.access(WS, os.X_OK)):
        sys.exit("warpscout binary not found after download")


def run(args, timeout=1800):
    log("$", " ".join(args))
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if p.stdout:
        log(p.stdout[-4000:])
    if p.stderr:
        log(p.stderr[-2000:])
    return p.returncode


def ensure_account():
    """Register a WARP account or rotate keys of the existing one."""
    if os.path.isfile(ACCOUNT):
        rc = run([WS, "register", "-a", ACCOUNT, "-t", "5"], timeout=300)
        if rc == 0:
            return
        log("register failed, trying fresh registration")
    rc = run([WS, "register", "-a", ACCOUNT, "-t", "5", "-fresh"], timeout=300)
    if rc != 0:
        sys.exit("warpscout register failed")


def parse_report(path):
    """Parse the warpscout report; returns list of dicts."""
    rows = {}
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = re.split(r"\s{2,}", line.strip())
            if len(parts) < 6:
                continue
            ep = parts[0]
            m = re.match(r"^([0-9a-fA-F.:]+):(\d+)$", ep)
            if not m:
                continue
            node = parts[1]
            seen = parts[2]
            def ms(s):
                d = re.search(r"(\d+)", s or "")
                return int(d.group(1)) if d else None
            ep_ping = ms(parts[3])
            tun_ping = ms(parts[4])
            loss = ms(parts[5]) or 0
            speed = None
            loc = ""
            rest = parts[6:]
            if rest:
                first = rest[0].strip()
                if first == "-" or first == "":
                    speed = None
                    loc = rest[1].strip() if len(rest) > 1 else ""
                elif re.fullmatch(r"\d+", first):
                    speed = int(first)
                    loc = rest[1].strip() if len(rest) > 1 else ""
                else:
                    loc = first
            cc = ""
            if "," in loc:
                cc = loc.rsplit(",", 1)[1].strip().upper()
            if not cc:
                continue
            d = rows.get(ep) or {}
            d.update({
                "endpoint": ep, "node": node, "seen_as": seen,
                "endpoint_ping_ms": ep_ping, "tunnel_ping_ms": tun_ping,
                "loss_pct": loss, "speed_mbps": speed,
                "city": loc.rsplit(",", 1)[0].strip() if "," in loc else loc,
                "country": cc,
            })
            rows[ep] = d
    return list(rows.values())


def main():
    ensure_warpscout()
    ensure_account()

    if os.path.exists(REPORT):
        os.remove(REPORT)
    if os.path.exists(CONF):
        os.remove(CONF)

    args = [WS, "scan", "-a", ACCOUNT, "-p", "awg", "-P", "-speed",
            "-n", SAMPLE, "-t", TIMEOUT]
    if COUNTRIES.strip():
        args += ["-country", COUNTRIES]
    args += ["-o", REPORT, "-conf", CONF]
    rc = run(args, timeout=3000)
    if not os.path.exists(REPORT):
        sys.exit("no warpscout report produced (rc=%s)" % rc)

    rows = parse_report(REPORT)
    log("parsed endpoints:", len(rows))
    if not rows:
        sys.exit("no endpoints parsed")

    by_country = defaultdict(list)
    for r in rows:
        by_country[r["country"]].append(r)

    def quality(r):
        # best by speed first, then loss, then tunnel ping
        return (r["loss_pct"] or 0, -(r["speed_mbps"] or 0), r["tunnel_ping_ms"] or 9999)

    template = ""
    if os.path.exists(CONF):
        template = open(CONF, "r", encoding="utf-8").read()

    def make_config(ep):
        if not template:
            return ""
        cfg = re.sub(r"(?m)^Endpoint\s*=.*$", "Endpoint = " + ep, template)
        if "MTU" not in cfg.split("\n[Peer]")[0]:
            cfg = cfg.replace("DNS = ", "MTU = 1280\nDNS = ", 1)
        return cfg

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = {"updated": now, "protocol": "awg", "countries": {}, "entries": []}
    for cc, lst in by_country.items():
        lst.sort(key=quality)
        top = lst[:TOP_N]
        for i, r in enumerate(top):
            e = dict(r)
            e["country"] = cc
            e["country_name"] = COUNTRY_NAMES.get(cc, cc)
            e["config"] = make_config(r["endpoint"]) if i == 0 or template else ""
            out["entries"].append(e)
        out["countries"][cc] = {
            "name": COUNTRY_NAMES.get(cc, cc),
            "best": top[0]["endpoint"],
            "top_speed_mbps": top[0].get("speed_mbps"),
            "top_ping_ms": top[0].get("tunnel_ping_ms"),
            "count": len(lst),
        }

    out["entries"].sort(key=lambda x: (x["country"], quality(x)))
    with open(POOL, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    log("wrote pool.json:", len(out["entries"]), "entries,",
        len(out["countries"]), "countries")
    for cc in sorted(out["countries"]):
        c = out["countries"][cc]
        log(" %-3s %-16s ping %-5s speed %-5s" % (
            cc, c["best"], c["top_ping_ms"], c["top_speed_mbps"]))


if __name__ == "__main__":
    main()
