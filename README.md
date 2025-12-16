A small, safe utility for changing a network interface's MAC (hardware) address on Linux and macOS. This tool focuses on safety, reversibility and auditability: it records the original MAC before attempting changes, provides a random-MAC generator, and logs operations.

# EtherVeil
EtherVeil is a hardened, stealth-first MAC address changer implemented as a single Python script: `etherveil.py`.

Summary
- Silent by default: no persistent cache files or logs are created.
- Linux: uses ioctl (`SIOCSIFHWADDR` / `SIOCGIFHWADDR`) for in-process MAC set/get (no external `ip`/`ethtool` by default).
- macOS: silent in-process MAC getter (uses `getifaddrs` via `ctypes`). Setter is intentionally not implemented (safe no-op) because reliable in-process setters are fragile and driver-dependent.
- Windows: registry + netsh behavior is loud and therefore disabled by default; enable with the explicit `--use-windows-registry` flag.
- Vendor OUI updates (`--update-vendors`) download and parse the upstream Wireshark `manuf` file and load OUIs into memory only — nothing is written to disk.
- Random MACs are generated with the locally-administered bit set.

Prerequisites & Safety
- Python 3.8+.
- Administrative privileges required to change interface addresses (root on Linux/macOS, elevated prompt on Windows).
- `--update-vendors` requires the `requests` package; the script will print instructions if `requests` is not installed.

Quick Examples

- List available vendors (built-in + in-memory):

```bash
python etherveil.py --list-vendors
```

- Generate a random locally-administered MAC and simulate the change for `eth0`:

```bash
python etherveil.py eth0 -r --simulate -V
```

- Set a vendor-based MAC (vendor name from `--list-vendors`):

```bash
python etherveil.py eth0 -v DELL -V
```

- Reset interface to the permanent hardware MAC (uses session-cached value when available):

```bash
python etherveil.py eth0 -x -V
```

CLI Flags
- `-m, --mac`: Manual MAC to set (format `XX:XX:XX:XX:XX:XX`).
- `-r, --random`: Generate a random locally-administered MAC.
- `-v, --vendor`: Use vendor OUI from the built-in or in-memory list.
- `--list-vendors`: Show known vendors and OUIs.
-- `--update-vendors`: Download and load Wireshark `manuf` OUIs into memory (requires `requests`).
- `--use-windows-registry`: Opt-in to Windows registry + netsh method (loud). Disabled by default.
- `-x, --reset`: Reset the interface to permanent hardware MAC (session fallback when permanent read is unavailable).
- `-V, --verbose`: Verbose output. Otherwise the tool is silent except for errors.
- `--simulate`: Dry-run; show actions but do not change the system.

Behavior Notes
- Linux: uses native ioctl calls for stealth. If ioctl fails the operation will fail rather than falling back to noisy external commands.
- macOS: getter is silent. Setter is not implemented by default to avoid instability; if you need an experimental setter, request it and test in a controlled environment.
- Windows: registry + `netsh` enable/disable is noisy; the script will not perform such actions unless `--use-windows-registry` is specified.
- Vendor updates: `--update-vendors` only updates an in-memory OUI map for the running process. No files are created on disk.

Security & Forensics
- The tool minimizes forensic traces by avoiding disk writes and external command fallbacks on UNIX-like systems.
- Random MACs set the locally-administered bit so addresses look legitimate to observers.

Testing Recommendations
- Use `--simulate -V` to preview what would happen without making changes.
- Test all operations in a controlled environment with appropriate backups.

Notes & Caveats
- Some OS or driver combinations may not allow MAC changes or may restore the hardware address on reboots or interface resets.
- Changing MACs can cause network disruption; use responsibly and only on systems you control.

