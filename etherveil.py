#!/usr/bin/env python3
"""
EtherVeil - Advanced MAC address changer (stealth-first)

This file is a copy of `mac_changer.py` adapted to the `etherveil` entry name.
"""
import os
import sys
import subprocess
import re
import argparse
import json
import fcntl
import socket
import struct
import random
import time
from typing import Optional, Dict, List


# ---------------------------
# Configuration / Constants
# ---------------------------

VENDORS = {
    'DELL': '00:14:22',
    'APPLE': '00:1C:B3',
    'INTEL': '00:1B:21',
    'CISCO': '00:1A:A0',
    'VMWARE': '00:0C:29',
    'HP': '00:1E:84',
    'BROADCOM': '00:10:18',
    'MEDIATEK': '00:0E:C6',
    'QUALCOMM': 'A4:5E:60',
    'ASUS': '00:0C:41',
}

# runtime-updated vendors (in-memory only; no disk writes)
RUNTIME_VENDORS: Dict[str, str] = {}

# session-cached permanent MAC addresses (no disk writes)
SESSION_PERMANENT: Dict[str, Optional[str]] = {}


def eprint(*args, **kwargs):
    print(*args, file=sys.stderr, **kwargs)


def is_admin() -> bool:
    try:
        if os.name == 'nt':
            import ctypes

            try:
                return ctypes.windll.shell32.IsUserAnAdmin() != 0
            except Exception:
                return False
        else:
            return os.geteuid() == 0
    except Exception:
        return False


def _random_mac_bytes() -> List[int]:
    return [random.randint(0x00, 0xFF) for _ in range(6)]


def format_mac(bytes_list: List[int]) -> str:
    return ':'.join(f"{b:02x}" for b in bytes_list)


def generate_random_mac(oui: Optional[str] = None) -> str:
    """Generate a random unicast MAC address. If `oui` is provided (XX:XX:XX) it will be used as prefix."""
    if oui:
        parts = [int(x, 16) for x in oui.split(':')]
        if len(parts) != 3:
            raise ValueError('OUI must be 3 bytes (XX:XX:XX)')
        rest = _random_mac_bytes()[3:6]
        mac_bytes = parts + rest
    else:
        mac_bytes = _random_mac_bytes()

    # Ensure unicast (LSB of first octet == 0) and set locally-administered bit (bit 1)
    mac_bytes[0] = (mac_bytes[0] & 0b11111110) | 0b00000010

    return format_mac(mac_bytes)


def list_vendors():
    vendors = load_vendors()
    for name, oui in vendors.items():
        print(f"{name}: {oui}")


def _vendor_cache_path() -> str:
    # removed disk caching: kept for API compatibility but not used
    return ''


def load_vendor_cache() -> Dict[str, str]:
    # No disk cache; return runtime vendors only
    return {k.upper(): v for k, v in RUNTIME_VENDORS.items()}


def save_vendor_cache(data: Dict[str, str]) -> bool:
    # Do not write to disk. Store in-memory for this session only.
    try:
        for k, v in data.items():
            RUNTIME_VENDORS[k.upper()] = v
        return True
    except Exception as ex:
        eprint(f'Failed to update runtime vendor cache: {ex}')
        return False


def load_vendors() -> Dict[str, str]:
    """Load built-in vendors and merge with cached vendors (cache takes precedence)."""
    merged = {k.upper(): v for k, v in VENDORS.items()}
    # runtime cache takes precedence
    merged.update(load_vendor_cache())
    return merged


# ---------------------------
# Darwin (macOS) helpers (get HW addr via getifaddrs)
# ---------------------------
def darwin_get_hwaddr(interface: str) -> Optional[str]:
    """Get MAC on macOS using getifaddrs and AF_LINK (no external commands)."""
    try:
        import ctypes

        libc = ctypes.CDLL('libc.dylib')

        class Sockaddr(ctypes.Structure):
            _fields_ = [
                ('sa_len', ctypes.c_ubyte),
                ('sa_family', ctypes.c_ubyte),
                ('sa_data', ctypes.c_char * 14),
            ]

        class Ifaddrs(ctypes.Structure):
            pass

        Ifaddrs._fields_ = [
            ('ifa_next', ctypes.POINTER(Ifaddrs)),
            ('ifa_name', ctypes.c_char_p),
            ('ifa_flags', ctypes.c_uint),
            ('ifa_addr', ctypes.POINTER(Sockaddr)),
            ('ifa_netmask', ctypes.c_void_p),
            ('ifa_ifu', ctypes.c_void_p),
            ('ifa_data', ctypes.c_void_p),
        ]

        ifap = ctypes.POINTER(Ifaddrs)()
        res = libc.getifaddrs(ctypes.byref(ifap))
        if res != 0:
            return None

        ptr = ifap
        AF_LINK = getattr(socket, 'AF_LINK', 18)
        result = None
        while ptr:
            ifa = ptr.contents
            name = ifa.ifa_name.decode() if ifa.ifa_name else ''
            if name == interface and bool(ifa.ifa_addr):
                sa = ifa.ifa_addr.contents
                if sa.sa_family == AF_LINK:
                    raw = ctypes.string_at(ctypes.addressof(sa), sa.sa_len)
                    # sockaddr_dl layout: [len(1), family(1), index(2), type(1), nlen(1), alen(1), slen(1), data...]
                    if len(raw) >= 8:
                        alen = raw[6]
                        if alen > 0:
                            data_offset = 8
                            mac_bytes = raw[data_offset:data_offset+alen]
                            result = ':'.join(f"{b:02x}" for b in mac_bytes)
                            break
            ptr = ifa.ifa_next

        libc.freeifaddrs(ifap)
        return result
    except Exception:
        return None


def darwin_set_hwaddr(interface: str, new_mac: str) -> bool:
    """Set MAC on macOS in-process.

    NOTE: Implementing an in-process setter for macOS reliably is complex and platform/driver-dependent.
    This function currently attempts a best-effort and will return False if not possible.
    """
    # For safety and portability we do not implement a fragile kernel/driver ioctl here.
    return False


# ---------------------------
# Linux ioctl helpers
# ---------------------------
SIOCGIFHWADDR = 0x8927
SIOCSIFHWADDR = 0x8924


def linux_get_hwaddr(interface: str) -> Optional[str]:
    """Get hardware MAC using ioctl SIOCGIFHWADDR (dependency-free, in-process).

    Returns MAC string or None.
    """
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ifname = interface.encode('utf-8')[:15]
        ifreq = struct.pack('256s', ifname)
        res = fcntl.ioctl(s.fileno(), SIOCGIFHWADDR, ifreq)
        # The MAC is at offset 18..24 in the returned struct
        mac = ':'.join('%02x' % b for b in res[18:24])
        return mac
    except Exception:
        return None


def linux_set_hwaddr(interface: str, new_mac: str) -> bool:
    """Set hardware MAC using ioctl SIOCSIFHWADDR (dependency-free, in-process).

    This performs an in-memory change and does not create disk artifacts.
    Requires root privileges.
    """
    # normalize
    hw = bytes.fromhex(new_mac.replace(':', ''))
    if len(hw) != 6:
        raise ValueError('MAC must be 6 bytes')
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    ifname = interface.encode('utf-8')[:15]
    # sockaddr structure: family (unsigned short) + 6 bytes addr + padding
    # Pack: 16sH6s8s (name, family, addr, pad)
    # Use ARPHRD_ETHER / AF_UNIX value 1 for the hardware family
    family = 1
    ifreq = struct.pack('16sH6s8s', ifname, family, hw, b'')
    try:
        fcntl.ioctl(s.fileno(), SIOCSIFHWADDR, ifreq)
        return True
    except Exception:
        return False


def update_vendors_from_remote(timeout: int = 10) -> Optional[int]:
    """Download the Wireshark manuf file and cache parsed OUIs.

    Returns number of vendors saved or None on error.
    """
    url = 'https://gitlab.com/wireshark/wireshark/-/raw/master/manuf'
    try:
        try:
            import requests
        except ImportError:
            eprint('The `requests` library is required to update vendors. Install with: pip install requests')
            return None

        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        text = resp.text
        parsed: Dict[str, str] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            oui_token = parts[0]
            vendor = parts[1]
            # normalize oui to XX:XX:XX
            raw = oui_token.replace(':', '').replace('-', '').upper()
            if len(raw) < 6:
                continue
            raw = raw[:6]
            try:
                oui = ':'.join(raw[i:i+2] for i in range(0, 6, 2))
            except Exception:
                continue
            parsed[vendor.upper()] = oui

        if not parsed:
            eprint('No vendors parsed from remote source')
            return None

        ok = save_vendor_cache(parsed)
        if not ok:
            return None
        return len(parsed)

    except requests.exceptions.RequestException as ex:
        eprint(f'Network error while updating vendors: {ex}')
        return None
    except Exception as ex:
        eprint(f'Unexpected error while updating vendors: {ex}')
        return None


def is_valid_mac(mac: str) -> bool:
    return re.match(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", mac) is not None


def run_cmd(cmd: List[str], capture_output: bool = True) -> subprocess.CompletedProcess:
    """Run a command safely without invoking a shell."""
    return subprocess.run(cmd, check=False, capture_output=capture_output, text=True)


def get_current_mac(interface: str) -> Optional[str]:
    """Get current MAC address for the interface in a cross-platform manner."""
    try:
        if sys.platform.startswith('linux'):
            # Use only ioctl-based retrieval for stealth
            return linux_get_hwaddr(interface)
        elif sys.platform == 'darwin':
            return darwin_get_hwaddr(interface)
        elif os.name == 'nt':
            # Use PowerShell to get MAC for interface name
            ps = f"Get-NetAdapter -Name '{interface}' | Select-Object -ExpandProperty MacAddress"
            cp = run_cmd(['powershell', '-Command', ps])
            out = cp.stdout
        else:
            return None

        mac_match = re.search(r"([0-9A-Fa-f]{2}[:\-]){5}([0-9A-Fa-f]{2})", out)
        if mac_match:
            return mac_match.group(0).replace('-', ':')
    except Exception:
        return None
    return None


def get_permanent_mac(interface: str) -> Optional[str]:
    """Attempt to retrieve the hardware/permanent MAC for interface.

    For Linux uses `ethtool -P`. For others, falls back to current MAC which is cached in-session.
    """
    try:
        if sys.platform.startswith('linux'):
            # Dependency-free: read sysfs permanent address only
            try:
                path = f'/sys/class/net/{interface}/address'
                if os.path.exists(path):
                    with open(path, 'r', encoding='utf-8') as f:
                        data = f.read().strip()
                        if data:
                            return data.lower()
            except Exception:
                return None
        elif sys.platform == 'darwin':
            return get_current_mac(interface)
        elif os.name == 'nt':
            # Try WMIC to get PermanentAddress
            cp = run_cmd(['wmic', 'nic', 'where', f"NetConnectionID='{interface}'", 'get', 'PermanentAddress', '/value'])
            if cp.returncode == 0 and cp.stdout:
                m = re.search(r"PermanentAddress=(?P<mac>[0-9A-Fa-f]+)", cp.stdout)
                if m:
                    raw = m.group('mac')
                    # WMIC may return MAC without separators
                    if len(raw) == 12:
                        return ':'.join(raw[i:i+2] for i in range(0, 12, 2)).lower()
            # fallback
            return get_current_mac(interface)
    except Exception:
        return get_current_mac(interface)
    return None


def change_mac_linux(interface: str, new_mac: str, verbose: bool = False) -> bool:
    # Use ioctl-based in-process method for stealth
    ok = linux_set_hwaddr(interface, new_mac)
    if not ok and verbose:
        eprint('linux_set_hwaddr failed')
    return ok


def change_mac_darwin(interface: str, new_mac: str, verbose: bool = False) -> bool:
    # Attempt in-process setter; if not implemented, fail gracefully to preserve stealth.
    try:
        ok = darwin_set_hwaddr(interface, new_mac)
        if not ok and verbose:
            eprint('darwin_set_hwaddr not implemented or failed')
        return ok
    except Exception as ex:
        if verbose:
            eprint(f'darwin_set_hwaddr exception: {ex}')
        return False


def find_windows_adapter_guid(interface: str) -> Optional[str]:
    # Legacy: kept for compatibility but prefer device id path in registry-based implementation
    cp = run_cmd(['wmic', 'nic', 'where', f"NetConnectionID='{interface}'", 'get', 'GUID', '/value'])
    if cp.returncode == 0 and cp.stdout:
        m = re.search(r'GUID=(?P<g>[0-9A-Fa-f\-\{\}]+)', cp.stdout)
        if m:
            return m.group('g').strip()
    return None


def find_registry_subkey_for_guid(guid: str) -> Optional[str]:
    # Deprecated: keep a fallback that searches the registry via 'reg' tool
    class_key = r"HKLM\SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}"
    for i in range(0, 256):
        sub = f"{class_key}\\{i:04d}"
        cp = run_cmd(['reg', 'query', sub, '/v', 'NetCfgInstanceId'])
        if cp.returncode == 0 and cp.stdout:
            if guid.lower() in cp.stdout.lower():
                return sub
    return None


def change_mac_windows(interface: str, new_mac: str, verbose: bool = False) -> bool:
    # If registry method is not allowed, refuse to perform loud Windows actions.
    if not globals().get('ALLOW_WINDOWS_REGISTRY', False):
        if verbose:
            eprint('Windows registry method disabled for stealth; enable with --use-windows-registry')
        return False

    # Prefer a registry-based approach using winreg and WMIC to map interface -> DeviceID
    try:
        import winreg
    except Exception:
        if verbose:
            eprint('winreg not available on this platform')
        return False

    # Get DeviceID for the adapter
    cp = run_cmd(['wmic', 'nic', 'where', f"NetConnectionID='{interface}'", 'get', 'DeviceID', '/value'])
    if cp.returncode != 0 or not cp.stdout:
        if verbose:
            eprint('Failed to query WMIC for DeviceID')
        return False
    m = re.search(r'DeviceID=(?P<id>\d+)', cp.stdout)
    if not m:
        if verbose:
            eprint('Could not parse DeviceID from WMIC output')
        return False
    devnum = int(m.group('id'))

    sub_key = rf"SYSTEM\CurrentControlSet\Control\Class\{{4D36E972-E325-11CE-BFC1-08002BE10318}}\{devnum:04d}"

    try:
        # Try to open writable key (use 64-bit view if available)
        access = winreg.KEY_WRITE
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub_key, 0, access | winreg.KEY_WOW64_64KEY)
        except Exception:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub_key, 0, access)

        with key:
            val = new_mac.replace(':', '').upper()
            if val:
                winreg.SetValueEx(key, 'NetworkAddress', 0, winreg.REG_SZ, val)
            else:
                try:
                    winreg.DeleteValue(key, 'NetworkAddress')
                except FileNotFoundError:
                    pass
    except Exception as ex:
        if verbose:
            eprint(f'Failed to write registry value: {ex}')
        return False

    # Restart interface via netsh
    cp2 = run_cmd(['netsh', 'interface', 'set', 'interface', interface, 'admin=disable'])
    time.sleep(1)
    cp3 = run_cmd(['netsh', 'interface', 'set', 'interface', interface, 'admin=enable'])
    if cp2.returncode != 0 or cp3.returncode != 0:
        if verbose:
            eprint('Failed to restart interface via netsh')
        return False
    return True


def clear_windows_networkaddress(interface: str, verbose: bool = False) -> bool:
    if not globals().get('ALLOW_WINDOWS_REGISTRY', False):
        if verbose:
            eprint('Windows registry method disabled for stealth; enable with --use-windows-registry')
        return False

    try:
        import winreg
    except Exception:
        if verbose:
            eprint('winreg not available on this platform')
        return False

    cp = run_cmd(['wmic', 'nic', 'where', f"NetConnectionID='{interface}'", 'get', 'DeviceID', '/value'])
    if cp.returncode != 0 or not cp.stdout:
        if verbose:
            eprint('Failed to query WMIC for DeviceID')
        return False
    m = re.search(r'DeviceID=(?P<id>\d+)', cp.stdout)
    if not m:
        if verbose:
            eprint('Could not parse DeviceID from WMIC output')
        return False
    devnum = int(m.group('id'))

    sub_key = rf"SYSTEM\CurrentControlSet\Control\Class\{{4D36E972-E325-11CE-BFC1-08002BE10318}}\{devnum:04d}"

    try:
        access = winreg.KEY_WRITE
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub_key, 0, access | winreg.KEY_WOW64_64KEY)
        except Exception:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub_key, 0, access)

        with key:
            try:
                winreg.DeleteValue(key, 'NetworkAddress')
            except FileNotFoundError:
                pass
    except Exception as ex:
        if verbose:
            eprint(f'Failed to modify registry: {ex}')
        return False

    # restart interface
    run_cmd(['netsh', 'interface', 'set', 'interface', interface, 'admin=disable'])
    time.sleep(1)
    run_cmd(['netsh', 'interface', 'set', 'interface', interface, 'admin=enable'])
    return True


def change_mac(interface: str, new_mac: str, verbose: bool = False, simulate: bool = False) -> bool:
    if simulate:
        if verbose:
            print(f"Simulate: would set {interface} to {new_mac}")
        return True

    if sys.platform.startswith('linux'):
        return change_mac_linux(interface, new_mac, verbose)
    elif sys.platform == 'darwin':
        return change_mac_darwin(interface, new_mac, verbose)
    elif os.name == 'nt':
        return change_mac_windows(interface, new_mac, verbose)
    else:
        eprint('Unsupported platform')
        return False


def reset_mac(interface: str, verbose: bool = False, simulate: bool = False) -> bool:
    """Reset interface MAC to permanent hardware address (best-effort).

    Uses ethtool on Linux; on others uses session-captured value if available.
    """
    if simulate:
        if verbose:
            print(f"Simulate: would reset {interface} to permanent MAC")
        return True

    perm = get_permanent_mac(interface)
    if not perm:
        # fallback to session cache
        perm = SESSION_PERMANENT.get(interface)

    if not perm:
        eprint('Could not determine permanent MAC for this interface in this session')
        return False

    if sys.platform.startswith('linux') or sys.platform == 'darwin':
        return change_mac(interface, perm, verbose)
    elif os.name == 'nt':
        # clearing NetworkAddress will restore permanent MAC
        return clear_windows_networkaddress(interface, verbose)
    else:
        eprint('Unsupported platform')
        return False


def main():
    parser = argparse.ArgumentParser(description='EtherVeil: Advanced MAC address changer (silent by default).')
    parser.add_argument('interface', help='Network interface name (e.g., eth0, Wi-Fi)')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('-m', '--mac', help='Manual MAC address to set (format: XX:XX:XX:XX:XX:XX)')
    group.add_argument('-r', '--random', action='store_true', help='Generate a random unicast MAC')
    group.add_argument('-v', '--vendor', help='Use vendor OUI to generate MAC (name from --list-vendors)')
    parser.add_argument('--list-vendors', action='store_true', help='List supported vendors and OUIs')
    parser.add_argument('--update-vendors', action='store_true', help='Download and cache updated OUI database from Wireshark (requires requests)')
    parser.add_argument('--use-windows-registry', action='store_true', help='Allow Windows registry+netsh method (loud). Disabled by default for stealth.')
    parser.add_argument('-x', '--reset', action='store_true', help='Reset interface MAC to permanent hardware address (session-only)')
    parser.add_argument('-V', '--verbose', action='store_true', help='Verbose output')
    parser.add_argument('--simulate', action='store_true', help='Do not execute changes; show what would run')
    args = parser.parse_args()

    # Set global flag for Windows registry usage
    globals()['ALLOW_WINDOWS_REGISTRY'] = bool(args.use_windows_registry)

    if args.list_vendors:
        list_vendors()
        return

    if args.update_vendors:
        count = update_vendors_from_remote()
        if count is None:
            eprint('Vendor update failed')
            sys.exit(1)
        else:
            # in-memory only
            print(f'Updated and loaded {count} vendors into memory (no disk cache)')
            # continue execution with updated vendors

    if not is_admin():
        eprint('Administrative privileges are required to change MAC addresses')
        sys.exit(1)

    # cache permanent MAC at session start
    SESSION_PERMANENT[args.interface] = get_permanent_mac(args.interface)

    # load merged vendors (built-in + cached)
    vendors = load_vendors()

    if args.reset:
        ok = reset_mac(args.interface, verbose=args.verbose, simulate=args.simulate)
        if not ok:
            eprint('Reset failed')
            sys.exit(1)
        if args.verbose:
            print('Reset successful')
        return

    # require one of manual/random/vendor
    if not (args.mac or args.random or args.vendor):
        eprint('You must specify one of -m/--mac, -r/--random, or -v/--vendor')
        parser.print_help()
        sys.exit(1)

    if args.mac:
        new_mac = args.mac
        if not is_valid_mac(new_mac):
            eprint('Invalid MAC format')
            sys.exit(1)
    elif args.random:
        new_mac = generate_random_mac()
    else:
        key = args.vendor.upper()
        if key not in vendors:
            eprint(f'Unknown vendor: {args.vendor}. Use --list-vendors to see supported vendors')
            sys.exit(1)
        new_mac = generate_random_mac(vendors[key])

    # perform change
    ok = change_mac(args.interface, new_mac, verbose=args.verbose, simulate=args.simulate)
    if not ok:
        eprint('Failed to change MAC')
        sys.exit(1)
    if args.verbose:
        print(f'Successfully set {args.interface} -> {new_mac}')


if __name__ == '__main__':
    main()
