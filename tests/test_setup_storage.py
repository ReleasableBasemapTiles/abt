"""setup_ubuntu.sh tunes the block layer and the ext4 filesystem for the md
RAID0 array the workspace sits on: read-ahead in whole stripes, and a
filesystem that allocates in whole stripes.

The planet host is four NVMe drives in RAID0 with a 256k chunk, so one full
stripe is 1 MiB. The script reads the array's geometry from sysfs and the
filesystem's from `tune2fs -l`; these tests give those functions a made-up
sysfs tree and sample tune2fs output. Nothing here touches a block device.
"""

import pytest

from setup_functions import call, needs_bash, run

pytestmark = needs_bash


def _md(sysfs, name, level="raid0", chunk_bytes=262144, disks=4):
    md = sysfs / "block" / name / "md"
    md.mkdir(parents=True)
    (md / "level").write_text(f"{level}\n")
    (md / "chunk_size").write_text(f"{chunk_bytes}\n")
    (md / "raid_disks").write_text(f"{disks}\n")


def test_the_array_geometry_is_read_from_sysfs(tmp_path):
    _md(tmp_path, "md0")

    assert call("md_geometry", "md0", tmp_path) == "raid0 256 4"


def test_a_partition_of_the_array_has_the_arrays_geometry(tmp_path):
    _md(tmp_path, "md127", chunk_bytes=524288, disks=8)

    assert call("md_geometry", "md127p1", tmp_path) == "raid0 512 8"


def test_a_device_that_is_not_an_md_array_has_no_geometry(tmp_path):
    (tmp_path / "block" / "nvme0n1" / "queue").mkdir(parents=True)

    result = run("md_geometry", "nvme0n1", tmp_path)

    assert result.returncode != 0
    assert result.stdout == ""


def test_a_mirror_reports_its_level_so_the_caller_can_leave_it_alone(tmp_path):
    # raid1 has no chunk: sysfs holds 0 there.
    _md(tmp_path, "md1", level="raid1", chunk_bytes=0, disks=2)

    assert call("md_geometry", "md1", tmp_path) == "raid1 0 2"


@pytest.mark.parametrize(
    "chunk_kb, disks, block_size, expected",
    [
        (256, 4, 4096, "64 256"),     # the planet host
        (512, 6, 4096, "128 768"),
        (256, 4, 1024, "256 1024"),
        (64, 2, 4096, "16 32"),
    ],
)
def test_ext4_stride_is_the_chunk_and_stripe_width_the_full_stripe(chunk_kb, disks, block_size, expected):
    assert call("ext4_stripe_target", chunk_kb, disks, block_size) == expected


TUNE2FS_ALIGNED = """\
tune2fs 1.47.2 (1-Jan-2025)
Filesystem volume name:   <none>
Filesystem UUID:          0b9d4b0e-8f0a-4a62-9f0e-2f3a6d0a7d11
Filesystem features:      has_journal ext_attr resize_inode dir_index filetype needs_recovery extent 64bit flex_bg sparse_super large_file huge_file dir_nlink extra_isize metadata_csum
Filesystem state:         clean
Block count:              3906469888
Reserved block count:     195323494
Free blocks:              3905000000
Block size:               4096
RAID stride:              64
RAID stripe width:        256
Journal backup:           inode blocks
"""

# mkfs.ext4 with no -E on a plain device: the two RAID lines are absent.
TUNE2FS_UNALIGNED = """\
tune2fs 1.47.2 (1-Jan-2025)
Block count:              3906469888
Reserved block count:     0
Block size:               4096
"""


def test_the_filesystem_geometry_is_read_from_tune2fs():
    assert call("ext4_geometry", stdin=TUNE2FS_ALIGNED) == "4096 64 256 5"


def test_a_filesystem_made_without_raid_options_has_no_stride():
    assert call("ext4_geometry", stdin=TUNE2FS_UNALIGNED) == "4096 0 0 0"


def test_read_ahead_is_four_full_stripes():
    assert call("storage_readahead_kb", 256, 4) == "4096"


@pytest.mark.parametrize(
    "chunk_kb, disks, expected",
    [
        (4, 2, "1024"),         # never under 1 MiB
        (1024, 16, "16384"),    # never over 16 MiB
    ],
)
def test_read_ahead_stays_within_bounds(chunk_kb, disks, expected):
    assert call("storage_readahead_kb", chunk_kb, disks) == expected


def test_the_udev_rules_set_read_ahead_on_raid0_arrays_only():
    rules = call("udev_storage_rules", 4096)

    array_rules = [line for line in rules.splitlines() if 'KERNEL=="md*"' in line]
    assert len(array_rules) == 1
    assert 'ATTR{md/level}=="raid0"' in array_rules[0]
    assert 'ATTR{queue/read_ahead_kb}="4096"' in array_rules[0]


def test_the_udev_rules_find_member_disks_by_signature_not_by_name():
    # NVMe names move between boots (nvme1n1 today, nvme3n1 tomorrow), so a
    # rule naming a device would tune the wrong one.
    rules = call("udev_storage_rules", 4096)

    member_rules = [line for line in rules.splitlines() if "linux_raid_member" in line]
    assert member_rules
    for line in member_rules:
        assert 'ENV{ID_FS_TYPE}=="linux_raid_member"' in line
        assert 'ENV{DEVTYPE}=="disk"' in line
        assert "nvme" not in line
    joined = "\n".join(member_rules)
    for setting in (
        'ATTR{queue/scheduler}="none"',
        'ATTR{queue/rq_affinity}="2"',
        'ATTR{queue/add_random}="0"',
        'ATTR{queue/wbt_lat_usec}="0"',
    ):
        assert setting in joined


def test_the_member_rules_leave_spinning_disks_alone():
    # The signature is the same on a member of any md array, a RAID1 pair of
    # hard disks included, and those need their I/O scheduler.
    rules = call("udev_storage_rules", 4096)

    member_rules = [line for line in rules.splitlines() if "linux_raid_member" in line]
    assert member_rules
    for line in member_rules:
        assert 'ATTR{queue/rotational}=="0"' in line


def test_each_udev_rule_sets_one_attribute():
    # wbt_lat_usec is missing on a kernel built without writeback throttling.
    # One attribute per rule, so a write that fails can't take the others on
    # its line with it.
    rules = call("udev_storage_rules", 4096)

    for line in rules.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        assert line.count('}="') == 1, line


@pytest.mark.parametrize(
    "options, name, present",
    [
        ("rw,noatime,stripe=256", "noatime", True),
        ("rw,relatime", "noatime", False),
        ("rw,noatime,discard", "discard", True),
        ("rw,noatime,nodiscard", "discard", False),
        ("rw,noatime,stripe=256", "stripe", False),
    ],
)
def test_a_mount_option_is_matched_whole(options, name, present):
    assert (run("has_mount_option", options, name).returncode == 0) is present
