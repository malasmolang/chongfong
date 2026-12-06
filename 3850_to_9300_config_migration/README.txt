Cisco 3850 to 9300 batch migration (Python 3.9+; standard library)

1. Replace sample source files in source_3850/ with full show running-config captures.
2. The script copies only VLAN blocks, SVI blocks, other interface blocks and
   static default routes from the source. Interface children are kept intact.
   IPv4 default routes (0.0.0.0 0.0.0.0) and IPv6 default routes (::/0), including
   VRF-qualified routes, are copied. Other source globals, including hostname,
   AAA, credentials, banners, ACL/VRF/QoS definitions, nondefault routes,
   ip routing and ip default-gateway, are excluded.
   A baseline is optional; omitted or empty/whitespace-only uses this same scope.
3. Run from this folder:
   python migrate.py --source-dir source_3850 --output-dir generated_9300 --diff-dir diff
   Optionally add --baseline baseline.cfg. This is an ordinary configuration file,
   with no placeholders or template syntax. For example:
   hostname NEW-9300
   ip routing
   Generated config = baseline commands + extracted source configuration.
   Baseline commands come first, then source VLANs, SVIs, interfaces and default
   routes. All baseline command blocks are retained in order, including any
   interface or routing settings supplied there. Overlapping blocks are emitted
   in that order without deduplication or conflict resolution; review the result.
   Capture wrappers, ordinary comments and blank lines are removed from the
   baseline. Top-level end commands are replaced by one final end after all
   extracted blocks. Banner text is preserved. Placeholders are not expanded;
   remove markers left over from an older baseline template.
   An explicitly named missing or unreadable baseline is an error.
   Add --force to replace existing outputs (including the sample outputs).
4. Review each generated config and its two-way difference report before deployment.

The report compares exact command occurrences in their hierarchical context.
It compares the full reference with the generated config, so reference-only
commands outside the migration scope are expected. Ordinary comments, blank
lines, end, common capture wrappers and command ordering are ignored.
It is not a semantic IOS XE validator. Nested command order changes
are not detected. Banner handling supports common delimiter formats, but arbitrary
multiline IOS constructs and terminal captures may need manual cleanup. Commands
and interface names are preserved without hardware-specific conversion; review
compatibility with the target C9300 before deployment. VLAN database contents
may require separate collection. Reports and
configs can contain credentials and should be stored securely.

Only the immediate source folder is scanned. Duplicate filename stems are rejected.
Failures are reported per switch; a nonzero exit code indicates a failed batch.
A write failure can leave a partial output pair; inspect before retrying with --force.
