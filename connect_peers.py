#!/usr/bin/env python3
"""
⚡ LND Auto-Connect Peers
Automatically discover and connect to top-ranking Lightning Network routing hubs from Mempool.space
with built-in gossip rate-limiting, multi-endpoint failover, and SBC / Raspberry Pi memory safeguards.

Author: borocode
Version: 1.1.0
License: MIT
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

VERSION = "1.1.0"

MEMPOOL_ENDPOINTS = [
    "https://mempool.space",
    "https://mempool.emzy.de",
    "https://mempool.bisq.services"
]

HEADERS = {
    "User-Agent": f"lnd-autoconnect-peers/{VERSION} (https://github.com/borocode/lnd-autoconnect-peers)"
}

def parse_arguments():
    parser = argparse.ArgumentParser(
        description="⚡ Auto-discover and connect to top Lightning Network routing hubs via LND."
    )
    parser.add_argument(
        "-v", "--version",
        action="version",
        version=f"%(prog)s {VERSION}"
    )
    parser.add_argument(
        "-c", "--count",
        type=int,
        default=25,
        help="Number of new high-capacity peers to connect to (default: 25)"
    )
    parser.add_argument(
        "-d", "--delay",
        type=float,
        default=2.5,
        help="Delay in seconds between peer connections to prevent gossip flooding (default: 2.5)"
    )
    parser.add_argument(
        "--container",
        type=str,
        default="lightning_lnd_1",
        help="Docker container name for LND (default: lightning_lnd_1)"
    )
    parser.add_argument(
        "--native",
        action="store_true",
        help="Use native lncli directly instead of Docker exec"
    )
    return parser.parse_args()

def fetch_mempool_api(path, timeout=12):
    """Fetches JSON from primary Mempool.space with automatic failover to mirror nodes."""
    for host in MEMPOOL_ENDPOINTS:
        url = f"{host}{path}"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
    return None

def get_base_command(is_native, container_name):
    if is_native:
        return ["lncli"]
    
    # Check if docker works without sudo
    res = subprocess.run(["docker", "info"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if res.returncode == 0:
        return ["docker", "exec", container_name, "lncli"]
    else:
        return ["sudo", "docker", "exec", container_name, "lncli"]

def main():
    args = parse_arguments()
    base_cmd = get_base_command(args.native, args.container)

    print("==========================================================")
    print(f"⚡ LND Auto-Connect Peers (v{VERSION})")
    print("==========================================================")
    print(f"🔧 Runner: {' '.join(base_cmd)}")
    print(f"⏱️ Gossip pacing: {args.delay}s per peer | Target batch: {args.count}")

    # Step 0: Verify LND Daemon Readiness
    print("⏳ Checking LND daemon readiness...", end=" ", flush=True)
    lnd_ready = False
    for attempt in range(15):
        try:
            cmd = base_cmd + ["getinfo"]
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            if proc.returncode == 0 and "identity_pubkey" in proc.stdout:
                lnd_ready = True
                print("🟢 LND is active and unlocked!")
                break
            elif "waiting to start" in (proc.stdout + proc.stderr):
                print(".", end="", flush=True)
            elif "wallet locked" in (proc.stdout + proc.stderr):
                print("\n⚠️ Wallet is locked. Waiting for unlock...", end=" ", flush=True)
        except Exception:
            print(".", end="", flush=True)
        time.sleep(2)

    if not lnd_ready:
        print("\n❌ LND is not responding or still starting. Please verify LND status.")
        sys.exit(1)

    # Step 1: Query existing peers
    print("🔍 Checking existing connected peers on your node...", end=" ", flush=True)
    already_connected = set()
    try:
        cmd = base_cmd + ["listpeers"]
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        if proc.returncode == 0:
            peers_data = json.loads(proc.stdout)
            for p in peers_data.get("peers", []):
                already_connected.add(p.get("pub_key"))
        print(f"Found {len(already_connected)} active peer(s).")
    except Exception as e:
        print(f"⚠️ Warning: Could not fetch active peers list: {e}")

    # Step 2: Fetch ranking candidate pools from Mempool API (with mirrors)
    candidates = []
    seen_pubkeys = set()

    ranking_paths = [
        "/api/v1/lightning/nodes/rankings/connectivity",
        "/api/v1/lightning/nodes/rankings/liquidity"
    ]

    print("🌐 Fetching top routing hubs from Mempool Network...", end=" ", flush=True)
    for path in ranking_paths:
        data = fetch_mempool_api(path, timeout=15)
        if data and isinstance(data, list):
            for node in data:
                pk = node.get("publicKey")
                if pk and pk not in seen_pubkeys:
                    seen_pubkeys.add(pk)
                    candidates.append(node)

    if not candidates:
        print("\n❌ Failed to query Mempool API from all mirrors. Check internet connection.")
        sys.exit(1)

    print(f"Loaded {len(candidates)} candidate hubs.")

    # Step 3: Filter for new targets
    new_targets = [n for n in candidates if n.get("publicKey") not in already_connected]
    print(f"🎯 Found {len(new_targets)} high-capacity hubs not yet connected.")

    target_count = min(args.count, len(new_targets))
    if target_count == 0:
        print("🎉 You are already connected to all top nodes in the ranking pool!")
        sys.exit(0)

    print(f"\n🚀 Stagger-connecting to {target_count} top peers...\n")

    success_count = 0
    already_count = 0
    failed_count = 0

    for i, node in enumerate(new_targets[:target_count], start=1):
        pubkey = node.get("publicKey")
        alias = node.get("alias") or "Unknown"
        channels = node.get("channels", 0)

        print(f"[{i:02d}/{target_count}] {alias[:22]:<22} ({channels} chans)...", end=" ", flush=True)

        # Resolve public sockets with fallback
        socket_addr = None
        node_data = fetch_mempool_api(f"/api/v1/lightning/nodes/{pubkey}", timeout=6)
        if node_data:
            sockets = node_data.get("sockets") or ""
            if sockets:
                socket_list = [s.strip() for s in sockets.split(",") if s.strip()]
                clearnet = [s for s in socket_list if not s.endswith(".onion:9735") and not s.endswith(".onion")]
                if clearnet:
                    socket_addr = clearnet[0]
                elif socket_list:
                    socket_addr = socket_list[0]

        if not socket_addr:
            print("⚠️ No public socket")
            failed_count += 1
            continue

        target = f"{pubkey}@{socket_addr}"
        cmd = base_cmd + ["connect", target, "--timeout=10s"]

        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=12)
            output = (proc.stdout + proc.stderr).lower()

            if "already connected" in output:
                print("✅ Already Connected")
                already_count += 1
            elif "initiated" in output or proc.returncode == 0:
                print("🟢 Connected!")
                success_count += 1
            else:
                if "timeout" in output or "deadline" in output:
                    print("⏳ Timed out")
                elif "connection refused" in output:
                    print("⛔ Connection refused")
                else:
                    err_msg = (proc.stderr or proc.stdout).strip().split("\n")[0]
                    print(f"⚠️ {err_msg[:32] if err_msg else 'Failed'}")
                failed_count += 1
        except subprocess.TimeoutExpired:
            print("⏳ Timed out")
            failed_count += 1
        except Exception as err:
            print(f"❌ Error: {err}")
            failed_count += 1

        time.sleep(args.delay)

    # Step 4: Final verification
    final_peer_count = len(already_connected) + success_count
    try:
        cmd = base_cmd + ["listpeers"]
        p_check = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        if p_check.returncode == 0:
            final_peer_count = len(json.loads(p_check.stdout).get("peers", []))
    except Exception:
        pass

    print("\n==========================================================")
    print(f"🎉 Complete! New Peers: {success_count} | Skipped/Failed: {failed_count}")
    print(f"⚡ Total Active Connected Peers on your node: {final_peer_count}")
    print("==========================================================")

if __name__ == "__main__":
    main()
