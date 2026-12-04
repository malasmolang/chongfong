Cisco 3850 to 9300 batch migration (Python 3.9+; standard library)

1. Replace sample source files in source_3850/ with full show running-config captures.
2. Edit baseline.cfg with approved global C9300 settings. Keep each of the four
   markers on a standalone line; do not add hostname/interface/VLAN blocks or end.
3. Run from this folder:
   python migrate.py --source-dir source_3850 --baseline baseline.cfg --output-dir generated_9300 --diff-dir differences
   Add --force to replace existing outputs (including the sample outputs).
4. Review each generated config and its two-way difference report before deployment.

The report compares exact command occurrences in their hierarchical context;
ordinary comments, blank lines, end, common capture wrappers and command ordering
are ignored. It is not a semantic IOS XE validator. Nested command order changes
are not detected. Banner handling supports common delimiter formats, but arbitrary
multiline IOS constructs and terminal captures may need manual cleanup. Global
site-specific routes, gateways, ACL/VRF/QoS definitions are not automatically
migrated. VLAN database contents may require separate collection. Reports and
configs can contain credentials and should be stored securely.

Only the immediate source folder is scanned. Duplicate filename stems are rejected.
Failures are reported per switch; a nonzero exit code indicates a failed batch.
A write failure can leave a partial output pair; inspect before retrying with --force.
