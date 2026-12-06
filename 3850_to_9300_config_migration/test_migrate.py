"""Regression checks for scoped migration and optional baselines."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import migrate


SOURCE = """switch#show running-config
Building configuration...
Current configuration : 1234 bytes
!
hostname ACCESS-01
ip routing
ip route 0.0.0.0 0.0.0.0 192.0.2.1
ip route vrf MANAGEMENT 0.0.0.0 0.0.0.0 192.0.2.254 200
ipv6 route ::/0 2001:db8::1
ipv6 route vrf MANAGEMENT ::/0 2001:db8::2
ip route 198.51.100.0 255.255.255.0 192.0.2.1
ip default-gateway 192.0.2.1
vrf definition MANAGEMENT
 address-family ipv4
 exit-address-family
ip access-list extended CLIENTS
 permit ip any any
class-map match-any CLIENTS
 match access-group name CLIENTS
policy-map CLIENTS
 class CLIENTS
  police 1000000
banner motd ^C
Authorized access only
interface GigabitEthernet9/9/9
ip route 0.0.0.0 0.0.0.0 203.0.113.1
end
!
^C
vlan 10
 name CLIENTS
interface Vlan10
 ip address 192.0.2.2 255.255.255.0
interface GigabitEthernet1/0/1
 switchport access vlan 10
!
end
switch#
"""
BASELINE = """hostname NEW-9300
ip routing
ip access-list extended CLIENTS
 permit ip any any
"""
EXPECTED = """vlan 10
 name CLIENTS
!
interface Vlan10
 ip address 192.0.2.2 255.255.255.0
!
interface GigabitEthernet1/0/1
 switchport access vlan 10
!
ip route 0.0.0.0 0.0.0.0 192.0.2.1
ip route vrf MANAGEMENT 0.0.0.0 0.0.0.0 192.0.2.254 200
ipv6 route ::/0 2001:db8::1
ipv6 route vrf MANAGEMENT ::/0 2001:db8::2
!
end
"""


class MigrationTests(unittest.TestCase):
    def test_no_or_empty_baseline_copies_only_requested_sections(self):
        for baseline in (None, '', ' \t\n', '! comments only\n'):
            with self.subTest(baseline=baseline):
                generated, _, counts = migrate.migrate(SOURCE, baseline)
                self.assertEqual(counts, (1, 1, 1, 4))
                self.assertEqual(generated, EXPECTED)
                _, removed, added = migrate.compare_configs(SOURCE, generated, 'source', 'output')
                self.assertGreater(removed, 0)
                self.assertEqual(added, 0)

    def test_plain_baseline_adds_settings_without_placeholders(self):
        for baseline in ('ip routing\n', BASELINE):
            with self.subTest(baseline=baseline):
                generated, _, counts = migrate.migrate(SOURCE, baseline)
                self.assertEqual(counts, (1, 1, 1, 4))
                expected = migrate.contextual_lines(baseline + EXPECTED)
                self.assertEqual(migrate.contextual_lines(generated), expected)
                self.assertTrue(generated.startswith(baseline.splitlines()[0] + '\n'))
                self.assertNotIn('hostname ACCESS-01', generated)

    def test_baseline_capture_and_end_do_not_terminate_extracted_config(self):
        baseline = ('new#show running-config\nBuilding configuration...\n'
                    'hostname NEW-9300\nbanner motd ^C\nend\n!\n^C\nend\nnew#\n')
        generated, _, _ = migrate.migrate(SOURCE, baseline)
        self.assertIn('banner motd ^C\nend\n!\n^C', generated)
        self.assertNotIn('new#', generated)
        self.assertEqual(generated.splitlines().count('end'), 2)
        self.assertTrue(generated.endswith(EXPECTED))

    def test_baseline_blocks_and_source_blocks_are_both_retained_in_order(self):
        baseline = ('interface GigabitEthernet1/0/1\n description BASELINE\n!\n'
                    'vlan 20\n name BASELINE\n!\n'
                    'ip route 0.0.0.0 0.0.0.0 192.0.2.10\nend\n')
        generated, _, _ = migrate.migrate(SOURCE, baseline)
        self.assertEqual(migrate.contextual_lines(generated),
                         migrate.contextual_lines(baseline) + migrate.contextual_lines(EXPECTED))
        self.assertLess(generated.index(' description BASELINE'),
                        generated.index(' switchport access vlan 10'))
        self.assertEqual(generated.splitlines().count('end'), 1)

    def test_hostname_is_not_required_or_copied(self):
        generated, _, _ = migrate.migrate(SOURCE.replace('hostname ACCESS-01\n', ''))
        self.assertEqual(generated, EXPECTED)

    def test_source_without_requested_sections_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'No VLANs'):
            migrate.migrate('hostname OLD\nip routing\nend\n')

    def test_source_without_default_route_does_not_invent_one(self):
        generated, _, counts = migrate.migrate('hostname OLD\ninterface Vlan20\n shutdown\nend\n')
        self.assertEqual(counts, (0, 1, 0, 0))
        self.assertEqual(generated, 'interface Vlan20\n shutdown\n!\nend\n')

    def test_cli_baseline_options_and_overwrite_protection(self):
        script = Path(migrate.__file__).resolve()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'source').mkdir()
            (root / 'source' / 'switch.cfg').write_text(SOURCE, encoding='utf-8')
            (root / 'empty.cfg').write_text('', encoding='utf-8')
            (root / 'baseline.cfg').write_text(BASELINE, encoding='utf-8')
            for name, baseline_args in (
                ('omitted', []),
                ('empty', ['--baseline', 'empty.cfg']),
                ('plain', ['--baseline', 'baseline.cfg']),
                ('missing', ['--baseline', 'missing.cfg']),
            ):
                with self.subTest(mode=name):
                    command = [sys.executable, str(script), '--source-dir', 'source',
                               '--output-dir', name + '-out', '--diff-dir', name + '-diff',
                               *baseline_args]
                    result = subprocess.run(command, cwd=root, capture_output=True, text=True)
                    if name == 'missing':
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn('missing.cfg', result.stderr)
                        self.assertFalse((root / (name + '-out')).exists())
                        continue
                    self.assertEqual(result.returncode, 0, result.stderr)
                    output = root / (name + '-out') / 'switch_9300.cfg'
                    before = output.read_bytes()
                    expected = EXPECTED if name != 'plain' else BASELINE + EXPECTED
                    self.assertEqual(migrate.contextual_lines(output.read_text(encoding='utf-8')),
                                     migrate.contextual_lines(expected))
                    self.assertIn('4 default routes', result.stdout)
                    retry = subprocess.run(command, cwd=root, capture_output=True, text=True)
                    self.assertNotEqual(retry.returncode, 0)
                    self.assertIn('already exists', retry.stderr)
                    self.assertEqual(output.read_bytes(), before)
                    forced = subprocess.run(command + ['--force'], cwd=root,
                                            capture_output=True, text=True)
                    self.assertEqual(forced.returncode, 0, forced.stderr)


if __name__ == '__main__':
    unittest.main()
