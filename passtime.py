#!/usr/bin/env python3
"""
Passtime — Norwegian passport appointment slot monitor.

Polls the Qmatic Web Booking API used by pass-og-id.politiet.no
and notifies you when slots open up at your chosen police stations.

Usage:
    # List all branches (police stations)
    python passtime.py --list-branches

    # List services for a branch
    python passtime.py --list-services --branch BRANCH_ID

    # Check available dates + times right now
    python passtime.py --check --branch BRANCH_ID --service SERVICE_ID

    # Monitor continuously (poll every 5 min, desktop notification)
    python passtime.py --monitor --branch BRANCH_ID --service SERVICE_ID

    # CI mode (GitHub Actions): single run, state file, SMS via Twilio
    python passtime.py --ci --state-file seen_slots.json

Requirements:
    pip install httpx rich
    (optional) pip install plyer   — for desktop notifications on macOS/Linux/Windows
"""

import argparse
import json
import os
import sys
import time
import datetime
import subprocess
import platform
from pathlib import Path

import httpx
from rich.console import Console
from rich.table import Table
from rich import box

# ─── Configuration ────────────────────────────────────────────────────────────

BASE_URL = "https://pass-og-id.politiet.no/qmaticwebbooking/rest/schedule"

HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "nb-NO,nb;q=0.9,no;q=0.8,nn;q=0.7,en-US;q=0.6,en;q=0.5",
    "cache-control": "no-cache",
    "pragma": "no-cache",
    "referer": "https://pass-og-id.politiet.no/timebestilling/index.html",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
}

KNOWN_BRANCHES = {
    "heimdal": "a5cb8090ab3cadc95b8e94fc2f90c7700e391b9fc0d2a1a31cbd54157d86eff1",
    "trondheim": "a7d1ce445762e13d9634fe8263262fd2faf362877741916a67ee82e26abd121b",
    "stjordal": "f687c6a208976fe6ac5f3b1966299e348fe537e59ba4e39dd209f8b6bd0e5398",
    "orkland": "6aabb5497793a7a45f44af72aecb111f6da3562730e2da49630fc2760ec539ef",
}

KNOWN_SERVICES = {
    "pass_norsk_1person": "9c9f4070899d6d3f85e2df162aae8e981fb79a81bc7b3f6bf6fb575542a3c4a4",
}

# Branches to check in CI mode
CI_BRANCHES = ["heimdal", "trondheim", "stjordal", "orkland"]
CI_SERVICE = "pass_norsk_1person"
CI_WEEKS_AHEAD = 3

CUSTOM_SLOT_LENGTH = 10

console = Console()

# ─── API Client ───────────────────────────────────────────────────────────────


class PasstimeClient:
    def __init__(self, timeout: float = 15.0):
        self.client = httpx.Client(
            base_url=BASE_URL,
            headers=HEADERS,
            timeout=timeout,
            follow_redirects=True,
        )

    def get_branches(self) -> list[dict]:
        resp = self.client.get("/branches")
        resp.raise_for_status()
        return resp.json()

    def get_services(self, branch_id: str) -> list[dict]:
        resp = self.client.get(f"/branches/{branch_id}/services;validate=true")
        resp.raise_for_status()
        return resp.json()

    def get_dates(self, branch_id: str, service_id: str) -> list[str]:
        resp = self.client.get(
            f"/branches/{branch_id}/dates"
            f";servicePublicId={service_id}"
            f";customSlotLength={CUSTOM_SLOT_LENGTH}"
        )
        resp.raise_for_status()
        return [d["date"] for d in resp.json()]

    def get_times(self, branch_id: str, service_id: str, date: str) -> list[dict]:
        resp = self.client.get(
            f"/branches/{branch_id}/dates/{date}/times"
            f";servicePublicId={service_id}"
            f";customSlotLength={CUSTOM_SLOT_LENGTH}"
        )
        resp.raise_for_status()
        return resp.json()

    def close(self):
        self.client.close()


# ─── State persistence ────────────────────────────────────────────────────────


def load_state(state_file: str) -> dict[str, list[str]]:
    """Load seen slots from JSON file. Returns {branch_alias: [slot_keys]}."""
    p = Path(state_file)
    if p.exists():
        data = json.loads(p.read_text())
        # Prune slots older than 4 weeks to prevent unbounded growth
        cutoff = (datetime.date.today() - datetime.timedelta(weeks=4)).isoformat()
        pruned = {}
        for branch, slots in data.items():
            pruned[branch] = [s for s in slots if s.split("|")[0] >= cutoff]
        return pruned
    return {}


def save_state(state_file: str, state: dict[str, list[str]]):
    Path(state_file).write_text(json.dumps(state, indent=2, ensure_ascii=False))


# ─── Notification helpers ─────────────────────────────────────────────────────


def notify_desktop(title: str, message: str):
    system = platform.system()
    try:
        if system == "Darwin":
            subprocess.run([
                "osascript", "-e",
                f'display notification "{message}" with title "{title}" sound name "Glass"'
            ], check=False)
        elif system == "Linux":
            subprocess.run(["notify-send", title, message], check=False)
    except Exception:
        pass


def notify_webhook(webhook_url: str, title: str, message: str):
    try:
        httpx.post(
            webhook_url,
            content=f"{title}\n\n{message}",
            headers={"Title": title},
            timeout=10.0,
        )
    except Exception as e:
        console.print(f"[red]Webhook notification failed: {e}[/red]")


def notify_sms(message: str):
    """Send SMS via Twilio. Reads credentials from environment variables."""
    account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
    from_number = os.environ.get("TWILIO_FROM_NUMBER")
    to_number = os.environ.get("TWILIO_TO_NUMBER")

    if not all([account_sid, auth_token, from_number, to_number]):
        console.print("[red]SMS: Missing TWILIO env vars[/red]")
        return

    try:
        resp = httpx.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json",
            auth=(account_sid, auth_token),
            data={
                "From": from_number,
                "To": to_number,
                "Body": message,
            },
            timeout=15.0,
        )
        if resp.status_code == 201:
            console.print("[green]SMS sent![/green]")
        else:
            console.print(f"[red]SMS failed ({resp.status_code}): {resp.text}[/red]")
    except Exception as e:
        console.print(f"[red]SMS error: {e}[/red]")


# ─── Commands ─────────────────────────────────────────────────────────────────


def cmd_list_branches(client: PasstimeClient):
    branches = client.get_branches()
    table = Table(title="Police Stations (Branches)", box=box.ROUNDED)
    table.add_column("Name", style="bold")
    table.add_column("Branch ID", style="dim")
    table.add_column("Address")
    table.add_column("City")

    for b in branches:
        table.add_row(
            b.get("name", "—"),
            b.get("id", "—"),
            b.get("addressLine1", "—"),
            b.get("addressCity", "—"),
        )

    console.print(table)
    console.print(f"\n[dim]Total: {len(branches)} branches[/dim]")

    out = Path("branches.json")
    out.write_text(json.dumps(branches, indent=2, ensure_ascii=False))
    console.print(f"[dim]Raw data saved to {out}[/dim]")


def cmd_list_services(client: PasstimeClient, branch_id: str):
    services = client.get_services(branch_id)
    table = Table(title="Available Services", box=box.ROUNDED)
    table.add_column("Name", style="bold")
    table.add_column("Service ID", style="dim", no_wrap=True)
    table.add_column("Duration (min)")

    for s in services:
        table.add_row(
            s.get("name", "—"),
            s.get("publicId", "—"),
            str(s.get("duration", "—")),
        )

    console.print(table)


def cmd_check(client: PasstimeClient, branch_ids: list[str], service_id: str, before_date: str | None):
    for branch_id in branch_ids:
        branch_label = _branch_label(branch_id)
        console.print(f"\n[bold cyan]Checking {branch_label}...[/bold cyan]")

        dates = client.get_dates(branch_id, service_id)
        if not dates:
            console.print("  [yellow]No available dates.[/yellow]")
            continue

        if before_date:
            dates = [d for d in dates if d < before_date]
            if not dates:
                console.print(f"  [yellow]No dates before {before_date}.[/yellow]")
                continue

        table = Table(box=box.SIMPLE)
        table.add_column("Date", style="bold")
        table.add_column("Available Times")

        for date in dates:
            times = client.get_times(branch_id, service_id, date)
            time_strs = [t.get("time", "?") if isinstance(t, dict) else str(t) for t in times]
            table.add_row(date, ", ".join(time_strs) if time_strs else "[dim]none[/dim]")

        console.print(table)
        console.print(f"  [green]{len(dates)} date(s) with availability[/green]")


def cmd_ci(client: PasstimeClient, state_file: str):
    """CI mode: single run, state persistence, SMS notification."""
    before_date = (datetime.date.today() + datetime.timedelta(weeks=CI_WEEKS_AHEAD)).isoformat()
    service_id = resolve_service(CI_SERVICE)

    state = load_state(state_file)
    all_new_slots: list[tuple[str, str, str]] = []  # (branch_label, date, time)

    console.print(f"[bold]CI check — before {before_date}[/bold]")

    for alias in CI_BRANCHES:
        branch_id = KNOWN_BRANCHES[alias]
        branch_label = alias.title()

        if alias not in state:
            state[alias] = []
        seen = set(state[alias])

        try:
            dates = client.get_dates(branch_id, service_id)
        except Exception as e:
            console.print(f"  [red]{branch_label}: Error — {e}[/red]")
            continue

        dates = [d for d in dates if d < before_date]
        if not dates:
            console.print(f"  {branch_label}: no dates within window")
            continue

        for date in dates:
            try:
                times = client.get_times(branch_id, service_id, date)
            except Exception:
                continue

            for t in times:
                time_str = t.get("time", str(t)) if isinstance(t, dict) else str(t)
                slot_key = f"{date}|{time_str}"
                if slot_key not in seen:
                    seen.add(slot_key)
                    all_new_slots.append((branch_label, date, time_str))

        state[alias] = sorted(seen)

    save_state(state_file, state)

    if all_new_slots:
        console.print(f"\n[bold green]{len(all_new_slots)} new slot(s) found![/bold green]")
        for label, date, t in all_new_slots:
            console.print(f"  {label}: {date} kl. {t}")

        # Build SMS — one message, max ~160 chars for single segment
        sms_lines = []
        # Group by branch
        by_branch: dict[str, list[tuple[str, str]]] = {}
        for label, date, t in all_new_slots:
            by_branch.setdefault(label, []).append((date, t))

        for label, slots in by_branch.items():
            if len(slots) <= 3:
                slot_strs = ", ".join(f"{d} {t}" for d, t in slots)
                sms_lines.append(f"{label}: {slot_strs}")
            else:
                first = f"{slots[0][0]} {slots[0][1]}"
                sms_lines.append(f"{label}: {first} +{len(slots)-1} til")

        sms = "Pass-ledig!\n" + "\n".join(sms_lines)
        sms += "\nhttps://pass-og-id.politiet.no/timebestilling/index.html"

        console.print(f"\n[dim]SMS ({len(sms)} chars):[/dim]")
        console.print(sms)
        notify_sms(sms)
    else:
        console.print("\nNo new slots.")


def cmd_test_sms(client: PasstimeClient):
    """Find the earliest slot across all CI branches and send a test SMS."""
    service_id = resolve_service(CI_SERVICE)
    earliest = None  # (branch_label, date, time)

    for alias in CI_BRANCHES:
        branch_id = KNOWN_BRANCHES[alias]
        label = alias.title()
        console.print(f"  Checking {label}...", end=" ")

        try:
            dates = client.get_dates(branch_id, service_id)
        except Exception as e:
            console.print(f"[red]error: {e}[/red]")
            continue

        if not dates:
            console.print("[dim]no dates[/dim]")
            continue

        first_date = dates[0]
        try:
            times = client.get_times(branch_id, service_id, first_date)
        except Exception:
            console.print(f"[yellow]{first_date} (no times)[/yellow]")
            continue

        if times:
            first_time = times[0].get("time", "?")
            console.print(f"[green]{first_date} kl. {first_time}[/green]")
            if earliest is None or f"{first_date}|{first_time}" < f"{earliest[1]}|{earliest[2]}":
                earliest = (label, first_date, first_time)
        else:
            console.print(f"[yellow]{first_date} (no times)[/yellow]")

    if earliest:
        label, date, t = earliest
        sms = f"Passtime TEST: Tidligste time er {label} {date} kl. {t}\nhttps://pass-og-id.politiet.no/timebestilling/index.html"
        console.print(f"\n[bold]Sending test SMS ({len(sms)} chars):[/bold]")
        console.print(sms)
        notify_sms(sms)
    else:
        console.print("\n[red]No slots found at any branch — cannot send test SMS[/red]")


def cmd_monitor(
    client: PasstimeClient,
    branch_ids: list[str],
    service_id: str,
    before_date: str | None,
    interval: int,
    webhook_url: str | None,
):
    seen_slots: dict[str, set[str]] = {}
    poll_count = 0

    console.print(f"[bold green]Monitoring started[/bold green] — polling every {interval}s")
    console.print(f"  Branches: {len(branch_ids)}")
    if before_date:
        console.print(f"  Only dates before: {before_date}")
    console.print(f"  Press Ctrl+C to stop\n")

    try:
        while True:
            poll_count += 1
            now = datetime.datetime.now().strftime("%H:%M:%S")
            console.print(f"[dim]── Poll #{poll_count} at {now} ──[/dim]")

            for branch_id in branch_ids:
                branch_label = _branch_label(branch_id)

                if branch_id not in seen_slots:
                    seen_slots[branch_id] = set()

                try:
                    dates = client.get_dates(branch_id, service_id)
                except Exception as e:
                    console.print(f"  [red]{branch_label}: Error fetching dates — {e}[/red]")
                    continue

                if before_date:
                    dates = [d for d in dates if d < before_date]

                if not dates:
                    console.print(f"  {branch_label}: [dim]no dates[/dim]")
                    continue

                new_slots = []
                for date in dates:
                    try:
                        times = client.get_times(branch_id, service_id, date)
                    except Exception:
                        continue

                    for t in times:
                        time_str = t.get("time", str(t)) if isinstance(t, dict) else str(t)
                        slot_key = f"{date}|{time_str}"
                        if slot_key not in seen_slots[branch_id]:
                            seen_slots[branch_id].add(slot_key)
                            new_slots.append((date, time_str))

                if new_slots:
                    msg_lines = [f"  {d} @ {t}" for d, t in new_slots]
                    msg = "\n".join(msg_lines)

                    console.print(f"  [bold green]{branch_label}: {len(new_slots)} NEW slot(s)![/bold green]")
                    console.print(msg)

                    notif_title = f"Pass-time: {len(new_slots)} nye timer!"
                    notif_body = f"{branch_label}\n" + "\n".join(
                        f"{d} kl. {t}" for d, t in new_slots[:5]
                    )
                    if len(new_slots) > 5:
                        notif_body += f"\n...og {len(new_slots) - 5} til"

                    notify_desktop(notif_title, notif_body)
                    if webhook_url:
                        notify_webhook(webhook_url, notif_title, notif_body)
                else:
                    console.print(f"  {branch_label}: {len(dates)} date(s), no new slots")

            time.sleep(interval)

    except KeyboardInterrupt:
        console.print("\n[bold]Monitoring stopped.[/bold]")


# ─── Helpers ──────────────────────────────────────────────────────────────────


def _branch_label(branch_id: str) -> str:
    for name, bid in KNOWN_BRANCHES.items():
        if bid == branch_id:
            return name.title()
    return branch_id[:16] + "..."


def resolve_branch(value: str) -> str:
    if value.lower() in KNOWN_BRANCHES:
        return KNOWN_BRANCHES[value.lower()]
    return value


def resolve_service(value: str) -> str:
    if value.lower() in KNOWN_SERVICES:
        return KNOWN_SERVICES[value.lower()]
    return value


# ─── CLI ──────────────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="Monitor Norwegian passport appointment availability.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list-branches", action="store_true", help="List all police stations")
    mode.add_argument("--list-services", action="store_true", help="List services for a branch")
    mode.add_argument("--check", action="store_true", help="One-shot check for available slots")
    mode.add_argument("--monitor", action="store_true", help="Continuously poll and notify")
    mode.add_argument("--ci", action="store_true", help="CI mode: single check with state + SMS")
    mode.add_argument("--test-sms", action="store_true", help="Send a test SMS with the earliest available slot")

    parser.add_argument("--branch", "-b", action="append", dest="branches",
                        help="Branch ID or alias (can specify multiple)")
    parser.add_argument("--service", "-s", default="pass_norsk_1person",
                        help="Service ID or alias (default: pass_norsk_1person)")
    parser.add_argument("--before", help="Only show slots before this date (YYYY-MM-DD)")
    parser.add_argument("--interval", "-i", type=int, default=300,
                        help="Polling interval in seconds for --monitor (default: 300)")
    parser.add_argument("--webhook", help="Webhook URL for notifications")
    parser.add_argument("--state-file", default="seen_slots.json",
                        help="State file for CI mode (default: seen_slots.json)")

    args = parser.parse_args()
    client = PasstimeClient()

    try:
        if args.list_branches:
            cmd_list_branches(client)
        elif args.list_services:
            if not args.branches:
                parser.error("--list-services requires --branch")
            cmd_list_services(client, resolve_branch(args.branches[0]))
        elif args.check:
            if not args.branches:
                parser.error("--check requires at least one --branch")
            bids = [resolve_branch(b) for b in args.branches]
            cmd_check(client, bids, resolve_service(args.service), args.before)
        elif args.test_sms:
            cmd_test_sms(client)
        elif args.ci:
            cmd_ci(client, args.state_file)
        elif args.monitor:
            if not args.branches:
                parser.error("--monitor requires at least one --branch")
            bids = [resolve_branch(b) for b in args.branches]
            sid = resolve_service(args.service)
            cmd_monitor(client, bids, sid, args.before, args.interval, args.webhook)
    finally:
        client.close()


if __name__ == "__main__":
    main()
