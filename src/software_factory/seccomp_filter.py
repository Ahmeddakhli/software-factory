"""Minimal hand-assembled seccomp-BPF deny-list for the local sandbox (x86_64 only).

No libseccomp dependency. Unknown architectures fail closed (the sandbox will not
run). This is a deny-list: it blocks syscalls that enable escape, tracing,
mounting, module loading, kernel keyrings, bpf and namespace re-entry. It does
not make arbitrary code safe by itself; it is one layer on top of bwrap
namespaces, dropped capabilities and cgroup limits.
"""

from __future__ import annotations

import platform
import struct

AUDIT_ARCH_X86_64 = 0xC000003E
_RET_ALLOW = 0x7FFF0000
_RET_KILL_PROCESS = 0x80000000
_RET_EPERM = 0x00050000 | 1  # SECCOMP_RET_ERRNO | EPERM
_X32_BIT = 0x40000000

DENIED_X86_64 = {
    "ptrace": 101, "syslog": 103, "mount": 165, "umount2": 166, "pivot_root": 155, "chroot": 161,
    "unshare": 272, "setns": 308, "keyctl": 250, "add_key": 248, "request_key": 249, "bpf": 321,
    "perf_event_open": 298, "kexec_load": 246, "kexec_file_load": 320, "reboot": 169, "swapon": 167,
    "swapoff": 168, "init_module": 175, "finit_module": 313, "delete_module": 176, "userfaultfd": 323,
    "process_vm_readv": 310, "process_vm_writev": 311, "open_by_handle_at": 304, "iopl": 172,
    "ioperm": 173, "acct": 163, "settimeofday": 164, "clock_settime": 227, "adjtimex": 159,
    "quotactl": 179, "mount_setattr": 442, "move_mount": 429, "open_tree": 428, "fsopen": 430,
    "fsconfig": 431, "fsmount": 432, "fspick": 433,
}


def _ins(code: int, jt: int, jf: int, k: int) -> bytes:
    return struct.pack("<HBBI", code, jt, jf, k)


def build_filter() -> bytes:
    if platform.machine() != "x86_64":
        raise RuntimeError("seccomp filter is only implemented for x86_64; failing closed")
    LD_ABS, JEQ, JGE, RET = 0x20, 0x15, 0x35, 0x06
    nrs = sorted(DENIED_X86_64.values())
    prog = [
        _ins(LD_ABS, 0, 0, 4),                       # arch
        _ins(JEQ, 1, 0, AUDIT_ARCH_X86_64),
        _ins(RET, 0, 0, _RET_KILL_PROCESS),
        _ins(LD_ABS, 0, 0, 0),                       # syscall nr
        _ins(JGE, 0, 1, _X32_BIT),                   # x32 ABI bypass -> kill
        _ins(RET, 0, 0, _RET_KILL_PROCESS),
    ]
    for i, nr in enumerate(nrs):
        remaining = len(nrs) - i - 1
        prog.append(_ins(JEQ, remaining + 1, 0, nr))  # match -> jump to EPERM return
    prog.append(_ins(RET, 0, 0, _RET_ALLOW))
    prog.append(_ins(RET, 0, 0, _RET_EPERM))
    return b"".join(prog)
