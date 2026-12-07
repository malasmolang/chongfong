#!/usr/bin/env python3
"""Parallel Cisco IOS/IOS XE operational snapshots and offline unified diffs."""
import argparse
import csv
import difflib
import getpass
import json
import os
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

# Edit this inventory before running capture. Hostname is optional.
DEVICES = [
    {'host': '172.20.20.9', 'hostname': 'SW1'},
    {'host': '172.20.20.10', 'hostname': 'SW2'},
    {'host': '172.20.20.11', 'hostname': 'SW3'},
    # Optional per-device overrides: 'device_type': 'cisco_ios', 'port': 22
]


COMMANDS = ('show vlan', 'show mac address-table', 'show cdp neighbors detail')
ERROR = re.compile(r'^\s*%\s*(?:Invalid input|Incomplete command|Ambiguous command|Authorization failed|Command authorization failed|Unrecognized command|Access denied)', re.I | re.M)


def safe(value):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', value).strip('.') or 'device'


def inventory():
    rows = DEVICES
    result = []
    for row in rows:
        host = (row.get('host') or '').strip()
        if not host:
            raise ValueError('Every DEVICES entry must have a host')
        port = int(row.get('port') or 22)
        if not 1 <= port <= 65535:
            raise ValueError(f'Invalid port for {host}')
        result.append(dict(host=host, port=port, device_type=(row.get('device_type') or 'cisco_ios').strip(), expected_hostname=(row.get('hostname') or '').strip()))
    if not result or len({(r['host'].lower(), r['port']) for r in result}) != len(result):
        raise ValueError('Inventory must contain devices with unique host/port pairs')
    return result


def collect_one(device, username, password, secret, timeout, strict):
    from netmiko import ConnectHandler
    record = dict(device, hostname=None, filename=None, errors=[], commands={})
    try:
        options = {k: device[k] for k in ('host', 'port', 'device_type')}
        with ConnectHandler(**options, username=username, password=password,
                            secret=secret, conn_timeout=timeout, auth_timeout=timeout,
                            banner_timeout=timeout, ssh_strict=strict,
                            system_host_keys=strict) as conn:
            if secret:
                conn.enable()
            prompt = conn.find_prompt().strip()
            hostname = re.sub(r'\([^)]*\)$', '', prompt.rstrip('#>').strip())
            if not hostname:
                raise ValueError('Unable to determine hostname from prompt')
            record['hostname'] = hostname
            if device['expected_hostname'] and hostname.lower() != device['expected_hostname'].lower():
                raise ValueError(f"Expected hostname {device['expected_hostname']}, received {hostname}")
            for command in COMMANDS:
                try:
                    output = conn.send_command(command, read_timeout=timeout, strip_prompt=True, strip_command=True)
                    if ERROR.search(output) or not output.strip():
                        record['errors'].append(f'{command}: rejected or empty output')
                    record['commands'][command] = output
                except Exception as exc:
                    record['errors'].append(f'{command}: {type(exc).__name__}: {exc}')
    except Exception as exc:
        record['errors'].append(f'{type(exc).__name__}: {exc}')
    return record


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def render(record):
    return '\n'.join(f'===== {cmd} =====\n{record["commands"].get(cmd, "[NOT CAPTURED]").rstrip()}\n' for cmd in COMMANDS)


def capture(args):
    devices = inventory()
    import netmiko  # dependency needed only for online capture
    folder = args.root / args.phase
    if folder.exists():
        if not args.force:
            raise ValueError(f'{folder} already exists; use --force to overwrite it or choose a new --root')
        shutil.rmtree(folder)
    username = args.username or os.getenv('CISCO_USERNAME') or input('SSH username: ')
    password = os.getenv('CISCO_PASSWORD') or getpass.getpass('SSH password: ')
    secret = (os.getenv('CISCO_ENABLE_SECRET') or getpass.getpass('Enable secret: ')) if args.enable else ''
    folder.mkdir(parents=True)
    records = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(collect_one, d, username, password, secret, args.timeout, args.verify_host_keys) for d in devices]
        for future in as_completed(futures):
            record = future.result()
            if record['hostname'] and record['commands']:
                name = f"{safe(record['hostname'])}__{safe(record['host'])}_{record['port']}.txt"
                if (folder / name).exists():
                    record['errors'].append('Filename collision; capture not written')
                else:
                    (folder / name).write_text(render(record), encoding='utf-8')
                    record['filename'] = name
            print(f"{'FAIL/PARTIAL' if record['errors'] else 'OK'} {record['host']} ({record['hostname'] or '?'})")
            records.append(record)
    records.sort(key=lambda r: (r['host'], r['port']))
    write_json(folder / 'manifest.json', {'phase': args.phase, 'timestamp': datetime.now(timezone.utc).isoformat(), 'commands': COMMANDS, 'devices': records})
    failed = sum(bool(r['errors']) for r in records)
    print(f'Captured {len(records)-failed}/{len(records)} successfully. See {folder / "manifest.json"}')
    return 1 if failed else 0


def normalized(command, output, raw):
    lines = [line.rstrip() for line in output.splitlines()]
    if raw:
        return lines
    if command == 'show cdp neighbors detail':
        # CDP holdtime is a countdown, not a topology change.
        lines = [re.sub(r'(?i)(Holdtime\s*:\s*)\d+(\s*sec)', r'\g<1>[ignored]\2', line) for line in lines]
    return lines


def load_phase(folder, match):
    data = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    result = {}
    for rec in data['devices']:
        key = ((rec['hostname'] or rec['expected_hostname'] or rec['host']).lower() if match == 'hostname' else f"{rec['host'].lower()}:{rec['port']}")
        if key in result:
            raise ValueError(f'Duplicate comparison key {key} in {folder}; use --match host or unique hostnames')
        result[key] = rec
    return result


def compare(args):
    pre = load_phase(args.root / 'pre', args.match)
    post = load_phase(args.root / 'post', args.match)
    folder = args.root / 'diff'
    if folder.exists():
        if not args.force:
            raise ValueError(f'{folder} already exists; use --force to overwrite it or archive/rename it')
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    summary = []
    for key in sorted(pre.keys() | post.keys()):
        before, after = pre.get(key), post.get(key)
        if before is None or after is None:
            summary.append([key, 'ONLY_POST' if before is None else 'ONLY_PRE', 'Device missing from one comparison inventory'])
            continue
        if before['errors'] or after['errors'] or any(c not in r['commands'] for r in (before, after) for c in COMMANDS):
            summary.append([key, 'INCOMPLETE', 'Check phase manifests; comparison skipped to prevent false removals'])
            continue
        chunks = []
        for cmd in COMMANDS:
            a = normalized(cmd, before['commands'][cmd], args.raw)
            b = normalized(cmd, after['commands'][cmd], args.raw)
            diff = list(difflib.unified_diff(a, b, fromfile=f'pre/{cmd}', tofile=f'post/{cmd}', lineterm=''))
            if diff:
                chunks.extend(diff + [''])
        if before['hostname'] != after['hostname']:
            chunks.insert(0, f"Hostname changed: {before['hostname']} -> {after['hostname']}")
        if chunks:
            filename = f'{safe(after["hostname"] or key)}__{safe(key)}.diff'
            if (folder / filename).exists():
                raise ValueError(f'Diff filename collision: {filename}')
            (folder / filename).write_text('\n'.join(chunks) + '\n', encoding='utf-8')
            summary.append([key, 'CHANGED', filename])
        else:
            summary.append([key, 'UNCHANGED', ''])
    with (folder / 'summary.csv').open('w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['device', 'status', 'details'])
        writer.writerows(summary)
    for row in summary:
        print(f'{row[1]:12} {row[0]}')
    print(f'Reports: {folder}')
    return 1 if any(r[1] in ('INCOMPLETE', 'ONLY_PRE', 'ONLY_POST') for r in summary) else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    cap = sub.add_parser('capture')
    cap.add_argument('phase', choices=['pre', 'post'])
    cap.add_argument('--root', type=Path, default=Path('snapshots'))
    cap.add_argument('--username')
    cap.add_argument('--force', action='store_true', help='delete and recreate the existing phase folder')
    cap.add_argument('--enable', action='store_true')
    cap.add_argument(
        '--verify-host-keys', action='store_true',
        help='require hosts to be present in known_hosts (disabled by default)',
    )
    cap.add_argument('--workers', type=int, default=10)
    cap.add_argument('--timeout', type=int, default=90)
    diff = sub.add_parser('diff')
    diff.add_argument('--root', type=Path, default=Path('snapshots'))
    diff.add_argument('--match', choices=['hostname', 'host'], default='hostname')
    diff.add_argument('--raw', action='store_true', help='Include CDP holdtime differences')
    diff.add_argument('--force', action='store_true', help='delete and recreate the existing diff folder')
    args = parser.parse_args()
    try:
        if args.action == 'capture':
            if args.workers < 1 or args.timeout < 1:
                raise ValueError('Workers and timeout must be positive')
            return capture(args)
        return compare(args)
    except (OSError, ValueError, ImportError, KeyError, csv.Error) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
