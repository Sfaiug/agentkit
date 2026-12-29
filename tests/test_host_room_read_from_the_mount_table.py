"""A host's room is the free space of each `virtiofs` mount the kernel's mount table lists,
whatever bytes its path holds and whatever else the table lists, and of WSL2's one `drvfs` mount
of the Windows drive `host.HOST_DRIVE` names, `/mnt/c` without it.

The kernel parts a row's fields with a space and escapes a space, tab, newline or backslash in a
path as a backslash and three octal digits; every other byte is the path's own, one no codec
reads included.  Offline: a mount table of the test's own (`host.PROC`) and statvfs answered per
path; nothing is mounted.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import gc, host

MIB = 1 << 20
WINDOWS = (rb"C:\134 /mnt/c 9p rw,noatime,aname=drvfs;path=C:\134;uid=1000,trans=fd 0 0" b"\n"
           rb"D:\134 /mnt/d 9p rw,noatime,aname=drvfs;path=D:\134;uid=1000,trans=fd 0 0" b"\n"
           rb"E:\134 /mnt/e 9p rw,noatime,aname=drvfs;path=E:\134;uid=1000,trans=fd 0 0" b"\n")
FREE = {"/mnt/c": 100, "/mnt/d": 200, "/mnt/e": 1}     # e: a nearly full USB stick


def holding(text):
    return lambda drive: drive.write_bytes(text)


def statvfs(free_mb):
    """A disk of 1050 MiB with `free_mb` left, beside the 50 it reserves for root."""
    return os.statvfs_result((MIB, MIB, 1050, free_mb + 50, free_mb, 0, 0, 0, 0, 255))


class MountTable(unittest.TestCase):
    def disk_use(self, table, shares, drive=lambda drive: None):
        """`host.disk_use` of a disk with 400 MiB used and 600 left, beside this mount table,
        these shares' free MiB by the path statvfs is handed and `host.HOST_DRIVE` as `drive`
        makes it, leaving no descriptor open."""
        with tempfile.TemporaryDirectory() as proc:
            (Path(proc) / "self").mkdir()
            (Path(proc) / "self/mounts").write_bytes(table)
            drive(Path(proc) / "ak-host-drive")
            open_before = os.listdir("/proc/self/fd")
            with patch.object(host, "PROC", Path(proc)), \
                    patch.object(host, "HOST_DRIVE", Path(proc) / "ak-host-drive"), \
                    patch.object(os, "statvfs", lambda path: statvfs(shares.get(path, 600))), \
                    patch.dict(os.environ, {"AK_HOST_READINGS": ""}):
                used = host.disk_use("/home/acme")
            self.assertEqual(os.listdir("/proc/self/fd"), open_before)
            return used

    def test_a_share_s_path_is_its_own_bytes(self):
        unreadable = b"/dev/vdb /mnt/acme-\xff ext4 rw 0 0\n"
        # no-break, em and next-line spaces and a line separator: Unicode's, never the kernel's
        named = [(name.encode(), name) for name in (f"/mnt/acme{chr(gap)}shared"
                                                    for gap in (0xa0, 0x2003, 0x85, 0x2028))]
        for written, path in [(rb"/mnt/acme\040shared", "/mnt/acme shared"),
                              (rb"/mnt/acme\134shared", "/mnt/acme\\shared"),
                              (b"/mnt/acme-\xff", os.fsdecode(b"/mnt/acme-\xff")), *named]:
            with self.subTest(path=path):
                self.assertEqual(self.disk_use(
                    unreadable + b"share " + written + b" virtiofs rw,relatime 0 0\n",
                    {path: 100}), (400, 500))

    def test_no_share_leaves_the_disk_its_own_room(self):
        self.assertEqual(self.disk_use(b"/dev/vda1 / ext4 rw 0 0\n", {}), (400, 1000))

    def test_unusable_backing_readings_cannot_hide_a_full_disk(self):
        bad = [-512, False, True, float("nan"), float("inf"), "0", None]
        with patch.dict(os.environ, {
            "AGENTKIT_GC_DISK_PERCENT": "85",
            "AK_HOST_READINGS": json.dumps({
                "disk_used_mb": 400, "disk_free_mb": 600, "virtiofs_free_mb": [0, *bad]}),
        }):
            self.assertEqual(host.disk_use("/home/acme"), (400, 400))
            self.assertEqual(host.backing_free_mb(), 0)
            self.assertEqual(gc.disk_pressure(), (100, 85))
        with patch.dict(os.environ, {
            "AGENTKIT_GC_DISK_PERCENT": "85",
            "AK_HOST_READINGS": json.dumps({
                "disk_used_mb": 400, "disk_free_mb": 600, "virtiofs_free_mb": bad}),
        }):
            self.assertEqual(host.disk_use("/home/acme"), (400, 1000))
            self.assertIsNone(host.backing_free_mb())
            self.assertIsNone(gc.disk_pressure())
        with patch.dict(os.environ, {
            "AGENTKIT_GC_DISK_PERCENT": "85",
            "AK_HOST_READINGS": json.dumps({
                "disk_used_mb": 8192, "disk_free_mb": -1, "virtiofs_free_mb": [0, -17]}),
        }), patch.object(gc.readings, "disk_hour", return_value=0):
            self.assertEqual(host.backing_free_mb(), 0)
            self.assertEqual(host.disk_use("/home/acme"), (8192, 8191))
            self.assertIsNotNone(gc.disk_short())
        shares = b"a /a virtiofs rw 0 0\nb /b virtiofs rw 0 0\n"
        self.assertEqual(self.disk_use(shares, {"/a": 0, "/b": -512}), (400, 400))
        self.assertEqual(self.disk_use(b"b /b virtiofs rw 0 0\n", {"/b": -512}), (400, 1000))

    def test_backing_alone_skips_unreadable_mounts_and_keeps_fractional_mib(self):
        with tempfile.TemporaryDirectory() as proc, patch.object(host, "PROC", Path(proc)), \
                patch.object(host, "HOST_DRIVE", Path(proc) / "ak-host-drive"), \
                patch.dict(os.environ, {"AK_HOST_READINGS": ""}):
            (host.PROC / "self").mkdir()
            mounts = host.PROC / "self/mounts"
            mounts.write_bytes(b"share /gone virtiofs rw 0 0\n")
            with patch.object(os, "statvfs", side_effect=OSError):
                self.assertIsNone(host.backing_free_mb())
            host.HOST_DRIVE.write_text("/mnt/d")
            mounts.write_bytes(mounts.read_bytes() + WINDOWS)
            with patch.object(os, "statvfs", side_effect=[OSError, statvfs(123.75)]) as read:
                self.assertEqual(host.backing_free_mb(), 123.75)
                self.assertEqual([call.args for call in read.call_args_list], [("/gone",), ("/mnt/d",)])
            with patch.object(os, "statvfs", side_effect=[statvfs(600), OSError, statvfs(123.75)]):
                self.assertEqual(host.disk_use("/home/acme"), (400, 523.75))
            with patch.dict(os.environ, {"AK_HOST_READINGS": "{}"}), \
                    patch.object(os, "statvfs", side_effect=AssertionError):
                self.assertIsNone(host.backing_free_mb())

    def test_wsl2_s_room_is_the_windows_drive_its_disk_grows_on(self):
        self.assertEqual(self.disk_use(WINDOWS, FREE), (400, 500))
        self.assertEqual(self.disk_use(WINDOWS, FREE, holding(b"/mnt/d/\n")), (400, 600))
        self.assertEqual(self.disk_use(WINDOWS, FREE, holding(b"/mnt//d\n")), (400, 1000))
        named = "/mnt/acme\xa0backup \u200d"      # Unicode's spaces and joiners, no control's
        table = WINDOWS + b"G: " + named.encode().replace(b" ", rb"\040") + b" 9p aname=drvfs 0 0\n"
        self.assertEqual(self.disk_use(table, {named: 50}, holding(named.encode())), (400, 450))
        self.assertEqual(self.disk_use(b"acme /mnt/c 9p rw,aname=acme;path=drvfs,trans=fd 0 0\n",
                                       FREE), (400, 1000))

    def test_a_drive_named_by_anything_but_one_absolute_line_watches_none(self):
        def link(drive):
            drive.with_name("d").write_bytes(b"/mnt/d")
            drive.symlink_to(drive.with_name("d"))
        # drives named with a tab and a line separator, to match a name read with either
        table = (WINDOWS + rb"F: /mnt/e\011data 9p aname=drvfs 0 0" b"\n"
                 + "G: /mnt/e\u2028data 9p aname=drvfs 0 0\n".encode())
        free = {**FREE, "/mnt/e\tdata": 1, "/mnt/e\u2028data": 1}
        for name, make in [("link", link), ("folder", Path.mkdir), ("fifo", os.mkfifo),
                           ("empty", holding(b"")), ("relative", holding(b"mnt/d")),
                           ("padded", holding(b"\t/mnt/e")), ("lines", holding(b"/mnt/e\n\n")),
                           ("tab", holding(b"/mnt/e\tdata\n")), ("nul", holding(b"/mnt/d\0")),
                           ("separator", holding("/mnt/e\u2028data".encode())),
                           ("bytes", holding(b"/mnt/\xff")),
                           ("long", holding(b"/mnt/d" + b"/" * 251))]:
            with self.subTest(name), tempfile.TemporaryDirectory() as folder, \
                    patch.object(host, "HOST_DRIVE", Path(folder) / "ak-host-drive"):
                make(host.HOST_DRIVE)
                self.assertIsNone(host._wsl_host_drive())
                self.assertEqual(self.disk_use(table, free, make), (400, 1000))

    def test_a_link_swapped_in_once_opened_reads_nothing_else(self):
        real_open = os.open

        def swapping(path, *args, **kw):
            fd = real_open(path, *args, **kw)
            if path == host.HOST_DRIVE:
                path.unlink()
                path.with_name("e").write_bytes(b"/mnt/e")
                path.symlink_to(path.with_name("e"))
            return fd
        with patch.object(os, "open", swapping):
            self.assertEqual(self.disk_use(WINDOWS, FREE, holding(b"/mnt/d")), (400, 600))


if __name__ == "__main__":
    unittest.main()
