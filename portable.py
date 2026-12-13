"""Install locked dependencies and launch MinePace on an existing server or a fresh local world."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
GAME = ROOT / "binding" / "game"
MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"


def download(url):
    with urlopen(url, timeout=45) as response:
        return response.read()


def server_jar():
    cache = ROOT / ".runtime"
    cache.mkdir(exist_ok=True)
    jar = cache / "server-1.16.5.jar"
    if not jar.exists():
        version = next(v for v in json.loads(download(MANIFEST))["versions"] if v["id"] == "1.16.5")
        asset = json.loads(download(version["url"]))["downloads"]["server"]
        data = download(asset["url"])
        if hashlib.sha1(data).hexdigest() != asset["sha1"]:
            raise RuntimeError("Minecraft server download failed checksum verification")
        temporary = jar.with_suffix(".tmp")
        temporary.write_bytes(data)
        temporary.replace(jar)
    return jar


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="launch a fresh Minecraft Java 1.16.5 world")
    parser.add_argument("--accept-eula", action="store_true", help="confirm acceptance of the Minecraft EULA")
    parser.add_argument("--seed", type=int, default=1569848318)
    parser.add_argument("--port", type=int, default=25585)
    parser.add_argument("--run-dir", type=Path)
    args, forwarded = parser.parse_known_args()
    if args.local and not args.accept_eula:
        parser.error("--local requires --accept-eula after reading https://www.minecraft.net/eula")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm or not shutil.which("node"):
        parser.error("Install Node.js 22 or newer with npm")
    if not (GAME / "node_modules" / "mineflayer" / "package.json").is_file():
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=GAME, check=True)
    directory = (args.run_dir or ROOT / "runs" / str(time.time_ns())).resolve()
    directory.mkdir(parents=True, exist_ok=not args.local)
    command = [sys.executable, "-m", "survival.run", "--port", str(args.port),
               "--mode", "hierarchical", "--steps", "unlimited", "--calls", "unlimited",
               "--output", str(directory / "report.json"), "--progress", str(directory / "progress.jsonl"),
               *forwarded]
    if not args.local:
        return subprocess.call(command, cwd=ROOT)
    java = shutil.which("java")
    if not java:
        parser.error("Install Java to launch the Minecraft 1.16.5 server")
    jar = server_jar()
    (directory / "eula.txt").write_text("eula=true\n", encoding="ascii")
    (directory / "server.properties").write_text(
        f"server-ip=127.0.0.1\nserver-port={args.port}\nlevel-seed={args.seed}\n"
        "online-mode=false\nspawn-protection=0\ndifficulty=peaceful\nview-distance=6\n",
        encoding="ascii")
    with (directory / "server.log").open("wb") as log:
        server = subprocess.Popen([java, "-Xms1G", "-Xmx2G", "-jar", str(jar), "nogui"],
                                  cwd=directory, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        try:
            print(f"Launching Minecraft. Logs: {directory}", flush=True)
            for _ in range(240):
                if server.poll() is not None:
                    raise RuntimeError(f"Minecraft exited. See {directory / 'server.log'}")
                if b"Done (" in (directory / "server.log").read_bytes():
                    return subprocess.call(command, cwd=ROOT)
                time.sleep(1)
            raise TimeoutError(f"Minecraft did not start. See {directory / 'server.log'}")
        finally:
            if server.poll() is None:
                try:
                    server.communicate(b"stop\n", timeout=20)
                except subprocess.TimeoutExpired:
                    server.terminate()
                    server.wait()


if __name__ == "__main__":
    raise SystemExit(run())
