# IOS XE migration operational checks

Standalone utility; no dependency on the configuration generator. Run on Linux in a Python environment supported by your installed pyATS release.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install 'pyats[full]'
read -rp 'Username: ' PYATS_USERNAME; export PYATS_USERNAME
read -rsp 'Password: ' PYATS_PASSWORD; echo; export PYATS_PASSWORD
read -rsp 'Enable password: ' PYATS_ENABLE; echo; export PYATS_ENABLE
```
Edit testbed.yaml and interface_mapping.csv before running. Use a unique site identifier per migration attempt. Unlisted ports retain their original name. Include changed uplinks, stack member numbers and port channels. The example addresses and mappings are placeholders.

```bash
python switch_migration_check.py pre --testbed testbed.yaml --device old3850 --site SITE01
# Perform migration separately and wait for convergence.
python switch_migration_check.py post --testbed testbed.yaml --device new9300 --site SITE01
python switch_migration_check.py compare --site SITE01 --mapping interface_mapping.csv
```

Snapshots are write-once per site/phase to prevent overwriting a baseline; use a new site identifier for another attempt or archive the existing directory. The script never calls configure and disables Unicon initialization commands. Use authorized read-only credentials with access to show commands. Connection behavior can depend on platform and AAA; test in a lab first. Raw output and parsed JSON may contain sensitive topology, IP and MAC information; protect the results directory.

Mandatory automated checks: interfaces, IP interface brief and VLANs. Missing/failed parsers are UNKNOWN rather than PASS. Optional checks (trunks, EtherChannel, STP, MAC, CDP/LLDP, routes, OSPF, version) report full structured changes for human review; these are not semantic or interface-mapped comparisons. Dynamic fields and hardware changes will appear. Empty output or parser errors need review; no protocol neighbors is not automatically a failure. The interface and VLAN field selections rely on Genie IOS XE schema and may need adaptation for particular releases. No active traffic probes are performed. This is not a complete service acceptance test. Validate endpoint reachability, redundancy, trunks, routing, and expected changes separately.

Exit codes for comparison: 0 no differences requiring attention; 1 failure; 2 incomplete/unknown or input error; 3 review needed. UNKNOWN takes priority over FAIL. Capture returns 2 if any mandatory collection fails, otherwise 0. See summary and CSV for full results regardless of code. Review all findings before approving migration.

Reference: https://developer.cisco.com/docs/pyats/parsing-device-output/
