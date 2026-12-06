#!/usr/bin/env python3
"""Offline IOS XE running-config migration. Python 3.9+, standard library only."""
import argparse
import re
import sys
from pathlib import Path
from collections import OrderedDict, Counter

def is_default_route(command):
    """Match static IPv4/IPv6 default routes, including named VRFs."""
    return re.match(
        r'^(?:ip\s+route(?:\s+vrf\s+\S+)?\s+0\.0\.0\.0\s+0\.0\.0\.0|'
        r'ipv6\s+route(?:\s+vrf\s+\S+)?\s+::/0)\s+\S', command) is not None

def sections(text):
    """Yield top-level commands and indented children; keep banners opaque."""
    current = None
    banner_delimiter = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if banner_delimiter is not None:
            current.append(line)
            if banner_delimiter in line:
                banner_delimiter = None
                yield current
                current = None
            continue
        if not line.strip() or line.lstrip().startswith('!'):
            continue
        if not line[0].isspace():
            if current:
                yield current
            current = [line]
            match = re.match(r'^banner \S+\s+(.+)$', line)
            if match:
                rest = match.group(1)
                delimiter = rest[:2] if rest.startswith('^') and len(rest) > 1 else rest[0]
                if delimiter not in rest[len(delimiter):]:
                    banner_delimiter = delimiter
        elif current:
            current.append(line)
    if banner_delimiter is not None:
        raise ValueError('Unterminated banner in configuration')
    if current:
        yield current


def clean_capture(text):
    """Remove common show-run wrappers, not configuration commands."""
    if '--More--' in text or '\x08' in text or '\x1b' in text:
        raise ValueError('Pagination or terminal control characters detected; recapture with terminal length 0.')
    lines = text.splitlines()
    # Strip wrappers only at the beginning, and prompt only after final end.
    while lines and (not lines[0].strip() or re.fullmatch(
        r'(?:Building configuration\.\.\.|Current configuration\s*:\s*\d+ bytes|\S+[>#]\s*show (?:running-config|run))',
        lines[0].strip(), re.I)):
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if len(lines) >= 2 and re.fullmatch(r'\S+[>#]', lines[-1].strip()) and lines[-2].strip() == 'end':
        lines.pop()
    return '\n'.join(lines)


def extract(text):
    vlans, svis, interfaces = OrderedDict(), OrderedDict(), OrderedDict()
    default_routes = []
    for block in sections(text):
        header = block[0]
        if re.fullmatch(r'vlan\s+[\d,\- ]+', header):
            vlans[header] = block
        elif header.startswith('interface '):
            name = header.split(maxsplit=1)[1]
            if name.lower().startswith('range '):
                raise ValueError('Unexpected interface range in running configuration: ' + name)
            target = svis if re.fullmatch(r'Vlan\d+', name, re.I) else interfaces
            if name in target:
                raise ValueError('Duplicate interface: ' + name)
            target[name] = block
        elif is_default_route(header):
            default_routes.append(header)
    if not any((vlans, svis, interfaces, default_routes)):
        raise ValueError('No VLANs, SVIs, interfaces or default routes found in source configuration.')
    return vlans, svis, interfaces, default_routes


def render_blocks(blocks):
    return '\n!\n'.join('\n'.join(b) for b in blocks.values())


def migrate(source, baseline=None):
    """Combine baseline commands with the selected source configuration blocks."""
    source = clean_capture(source)
    vlans, svis, interfaces, default_routes = extract(source)
    warnings = []
    if not vlans:
        warnings.append('No explicit VLAN definitions found; obtain VLAN database separately if needed.')
    warnings.append('Review interface commands, VLANs, stack/uplink layout, channel groups, VRFs, ACLs, QoS, routing and other global dependencies before deployment.')
    # Baseline commands come first so source blocks can use their dependencies.
    # Ignore top-level terminators; banner payload (including "end") stays intact.
    baseline_text = '\n!\n'.join(
        '\n'.join(block) for block in sections(clean_capture(baseline or ''))
        if block[0] != 'end')
    parts = [baseline_text, render_blocks(vlans), render_blocks(svis),
             render_blocks(interfaces), '\n'.join(default_routes)]
    output = '\n!\n'.join(part for part in parts if part)
    return output.rstrip() + '\n!\nend\n', warnings, (len(vlans), len(svis), len(interfaces), len(default_routes))




def contextual_lines(text):
    """Count commands by hierarchy, retaining repeats and ignoring block order.

    A key is (parent command, nested parent, ..., command). A command in one
    interface can never cancel out the same command in another interface.
    """
    counts = Counter()
    for block in sections(clean_capture(text)):
        header = block[0]
        if header == 'end':
            continue
        counts[(header,)] += 1
        if header.startswith('banner '):
            # Treat banner payload as ordered text, not IOS commands.
            for number, line in enumerate(block[1:], 1):
                counts[(header, f'[banner line {number}] {line}')] += 1
            continue
        stack = [(0, header)]
        for line in block[1:]:
            expanded = line.expandtabs(8)
            indent = len(expanded) - len(expanded.lstrip())
            command = line.strip()
            while stack and stack[-1][0] >= indent:
                stack.pop()
            key = tuple(parent for _, parent in stack) + (command,)
            counts[key] += 1
            stack.append((indent, command))
    return counts


def format_difference(title, differences):
    """Print differing commands grouped under their parent context."""
    lines = [title, f'Command occurrences: {sum(differences.values())}', '=' * 70]
    if not differences:
        return '\n'.join(lines + ['(none)'])
    groups = OrderedDict()
    for path, count in differences.items():
        groups.setdefault(path[:-1], []).append((path[-1], count))
    for context, commands in groups.items():
        lines.append('\n[' + (' > '.join(context) if context else 'GLOBAL') + ']')
        for command, count in commands:
            lines.append('  ' + command + (f'  [x{count}]' if count > 1 else ''))
    return '\n'.join(lines)


def compare_configs(reference, generated, reference_name, generated_name):
    """Return both directional differences and their occurrence counts."""
    old = contextual_lines(reference)
    new = contextual_lines(generated)
    removed = old - new
    added = new - old
    report = '\n\n'.join([
        f'Reference: {reference_name}\nGenerated: {generated_name}\n'
        'Comparison: exact command text within its configuration hierarchy.\n'
        'Ignores ordinary comments, blank lines, end, capture wrappers and command order.\n'
        'Source settings outside VLANs, SVIs, interfaces and static default routes are intentionally excluded.\n'
        'Parent context headings are labels, not additional differences.',
        format_difference('REFERENCE ONLY (3850, missing from 9300)', removed),
        format_difference('GENERATED ONLY (9300, absent from 3850)', added),
    ]) + '\n'
    return report, sum(removed.values()), sum(added.values())


def write_file(path, content, force):
    with path.open('w' if force else 'x', encoding='utf-8', newline='\n') as handle:
        handle.write(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, required=True)
    parser.add_argument('--baseline', type=Path,
                        help='Optional plain configuration prepended to extracted VLANs, SVIs, interfaces and default routes')
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--diff-dir', type=Path, required=True)
    parser.add_argument('--force', action='store_true', help='Overwrite existing generated files/reports')
    args = parser.parse_args()
    try:
        source_dir, output_dir, diff_dir = (p.resolve() for p in
            (args.source_dir, args.output_dir, args.diff_dir))
        if len({source_dir, output_dir, diff_dir}) != 3:
            raise ValueError('Source, output and diff folders must be different')
        if not source_dir.is_dir():
            raise ValueError(f'Source directory does not exist: {source_dir}')
        baseline = args.baseline.resolve() if args.baseline is not None else None
        baseline_text = baseline.read_text(encoding='utf-8-sig') if baseline is not None else None
        sources = sorted(p for p in source_dir.iterdir()
                         if p.is_file() and p.suffix.lower() in {'.txt', '.cfg', '.conf'}
                         and p.resolve() != baseline)
        if not sources:
            raise ValueError('No .txt, .cfg or .conf source files found')
        for directory in (output_dir, diff_dir):
            directory.mkdir(parents=True, exist_ok=True)
        # Include original extension in collision check; fail rather than overwrite.
        stems = [p.stem.casefold() for p in sources]
        if len(stems) != len(set(stems)):
            raise ValueError('Source filenames have duplicate stems; rename them before migration')
        protected = {p.resolve() for p in sources}
        if baseline is not None:
            protected.add(baseline)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'ERROR: {exc}\n')

    successes = failures = 0
    for source_path in sources:
        output_path = output_dir / f'{source_path.stem}_9300.cfg'
        diff_path = diff_dir / f'{source_path.stem}_diff.txt'
        try:
            for target in (output_path, diff_path):
                if target.resolve() in protected or target.is_symlink():
                    raise ValueError(f'Unsafe output path: {target}')
                if target.exists() and not args.force:
                    raise FileExistsError(f'{target} already exists; use --force to overwrite')
            reference = source_path.read_text(encoding='utf-8-sig')
            generated, warnings, counts = migrate(reference, baseline_text)
            report, removed, added = compare_configs(reference, generated,
                                                       source_path.name, output_path.name)
            write_file(output_path, generated, args.force)
            write_file(diff_path, report, args.force)
            successes += 1
            print(f'OK {source_path.name}: {counts[0]} VLAN blocks, {counts[1]} SVIs, '
                  f'{counts[2]} interfaces, {counts[3]} default routes; '
                  f'{removed} reference-only, {added} generated-only')
            for warning in warnings:
                print(f'  WARNING: {warning}', file=sys.stderr)
        except (OSError, ValueError, KeyError) as exc:
            failures += 1
            print(f'FAILED {source_path.name}: {exc}', file=sys.stderr)
    print(f'Batch complete: {successes} succeeded, {failures} failed')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
