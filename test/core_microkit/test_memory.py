# Copyright 2026, UNSW
# SPDX-License-Identifier: BSD-2-Clause

import xml.etree.ElementTree as et
from unittest.mock import MagicMock

import pytest

from acacia.arch import LargePage, aarch64, x86_64
from acacia.memory import IOAddressSpace, IOMap, Map, MemoryRegion, ranges_overlap
from acacia.system import AcaciaSystemError, System, SystemState


@pytest.fixture
def sdf():
    """A stand-in System for entity constructors."""
    return System(aarch64, paddr_top=0x10000000)


class TestMemoryRegion:
    def test_positive_size_required(self, sdf):
        with pytest.raises(ValueError, match="positive"):
            MemoryRegion(sdf, "test", 0)
        with pytest.raises(ValueError, match="positive"):
            MemoryRegion(sdf, "test", -1)

    def test_negative_paddr_rejected(self, sdf):
        with pytest.raises(ValueError, match="negative"):
            MemoryRegion(sdf, "test", 0x1000, paddr=-0x1000)

    def test_set_paddr_negative_rejected(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000, physical=True)
        with pytest.raises(ValueError, match="negative"):
            mr._set_paddr(-0x1000)
        assert mr.paddr is None

    def test_zero_paddr_allowed(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000, paddr=0)
        assert mr.physical
        assert mr.paddr == 0

    def test_paddr_sets_physical(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000, paddr=0x40000000)
        assert mr.physical
        assert mr.paddr == 0x40000000

    def test_no_paddr_virtual(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        assert not mr.physical
        assert mr.paddr is None

    def test_cached_true_default(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        assert mr.cached

    def test_cached_false(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000, cached=False)
        assert not mr.cached

    def test_prefill_bootinfo(self, sdf):
        mr = MemoryRegion(
            sdf, "bootinfo_x86_tsc_freq", size=0x1000, prefill_bootinfo="x86_tsc_freq"
        )
        root = et.Element("system")
        mr.render(root)
        mr_elem = root.find("memory_region")
        assert mr_elem is not None
        assert mr_elem.get("name") == "bootinfo_x86_tsc_freq"
        assert mr_elem.get("prefill_bootinfo") == "x86_tsc_freq"

    def test_render(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x2000)
        root = et.Element("system")
        mr.render(root)
        mr_elem = root.find("memory_region")
        assert mr_elem is not None
        assert mr_elem.get("name") == "test_mr"
        assert mr_elem.get("size") == "0x2000"


class TestMapPermissions:
    def test_write_only_rejected(self):
        with pytest.raises(ValueError, match="write-only"):
            Map.Permissions(r=False, w=True, x=False)

    def test_str_representation(self):
        p = Map.Permissions(r=True, w=True, x=False)
        assert str(p) == "rw"
        p = Map.Permissions(r=True, w=False, x=True)
        assert str(p) == "rx"
        p = Map.Permissions(r=False, w=False, x=True)
        assert str(p) == "x"
        p = Map.Permissions(r=True, w=False, x=False)
        assert str(p) == "r"

    def test_from_string(self):
        p = Map.Permissions("rwx")
        assert p.r and p.w and p.x
        p = Map.Permissions("rx")
        assert p.r and not p.w and p.x

    def test_from_string_case_insensitive(self):
        assert Map.Permissions("RW") == Map.Permissions(r=True, w=True)

    def test_string_and_flags_equivalent(self):
        assert Map.Permissions("rw") == Map.Permissions(r=True, w=True, x=False)
        assert Map.Permissions("r") != Map.Permissions("rw")

    def test_string_roundtrip(self):
        for s in ("r", "rw", "rx", "rwx", "x", "wx"):
            assert str(Map.Permissions(s)) == s

    def test_default_is_no_permissions(self):
        assert str(Map.Permissions()) == ""

    def test_invalid_string_char_rejected(self):
        with pytest.raises(ValueError, match="Only r, w, and x"):
            Map.Permissions("rwxc")

    def test_write_only_string_rejected(self):
        with pytest.raises(ValueError, match="write-only"):
            Map.Permissions("w")

    def test_string_and_flags_together_rejected(self):
        with pytest.raises(TypeError, match="not both"):
            Map.Permissions("r", w=True)

    def test_non_string_rejected(self):
        with pytest.raises(TypeError, match="must be a str"):
            Map.Permissions(True)  # type: ignore[arg-type]

    def test_non_bool_flag_rejected(self):
        with pytest.raises(TypeError, match="must be a bool"):
            Map.Permissions(r="false")  # type: ignore[arg-type]


class TestMap:
    def test_negative_vaddr_rejected(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        # -0x1000 is page aligned, so this must be caught by the sign check.
        with pytest.raises(ValueError, match="negative"):
            Map(mr, -0x1000, "rw")

    def test_string_permissions_parsing(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        m = Map(mr, 0x40000000, "rwx")
        assert m.perms.r and m.perms.w and m.perms.x

    def test_string_permissions_partial(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        m = Map(mr, 0x40000000, "rw")
        assert m.perms.r and m.perms.w and not m.perms.x

    def test_permissions_object_kept(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        p = Map.Permissions(r=True, x=True)
        m = Map(mr, 0x40000000, p)
        assert m.perms is p

    def test_permissions_string_too_long(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        with pytest.raises(ValueError, match="Only r, w, and x"):
            Map(mr, 0x40000000, "rwxc")

    def test_render_basic(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x1000)
        m = Map(mr, 0x40000000, "rw")
        parent = et.Element("parent")
        m.render(parent)
        map_elem = parent.find("map")
        assert map_elem.get("mr") == "test_mr"
        assert map_elem.get("vaddr") == "0x40000000"
        assert map_elem.get("perms") == "rw"

    def test_render_cached_false(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x1000)  # cached=False by default
        m = Map(mr, 0x40000000, "rw")
        parent = et.Element("parent")
        m.render(parent)
        map_elem = parent.find("map")
        assert map_elem.get("cached") is None

    def test_render_cached_true_omitted(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x1000, cached=True)
        m = Map(mr, 0x40000000, "rw")
        parent = et.Element("parent")
        m.render(parent)
        map_elem = parent.find("map")
        assert "cached" not in map_elem.attrib

    def test_render_setvar_vaddr(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x1000)
        m = Map(mr, 0x40000000, "rw", setvar_vaddr="my_vaddr")
        parent = et.Element("parent")
        m.render(parent)
        map_elem = parent.find("map")
        assert map_elem.get("setvar_vaddr") == "my_vaddr"


class TestIOMap:
    def test_negative_iovaddr_rejected(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        with pytest.raises(ValueError, match="negative"):
            IOMap(mr, -0x1000)

    def test_unreadable_and_unwritable_rejected(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        with pytest.raises(ValueError, match="unreadable and unwritable"):
            IOMap(mr, 0x40000000, allow_reads=False, allow_writes=False)

    def test_default_permissions_rw(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        iomap = IOMap(mr, 0x40000000)
        assert iomap.allow_reads
        assert iomap.allow_writes

    def test_read_only(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        iomap = IOMap(mr, 0x40000000, allow_writes=False)
        assert iomap.allow_reads
        assert not iomap.allow_writes

    def test_write_only_allowed(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        iomap = IOMap(mr, 0x40000000, allow_reads=False)
        assert not iomap.allow_reads
        assert iomap.allow_writes

    def test_render_rw(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x1000)
        iomap = IOMap(mr, 0x40000000)
        parent = et.Element("parent")
        iomap.render(parent)
        iomap_elem = parent.find("iomap")
        assert iomap_elem is not None
        assert iomap_elem.get("mr") == "test_mr"
        assert iomap_elem.get("iovaddr") == "0x40000000"
        assert iomap_elem.get("perms") == "rw"

    def test_render_read_only(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x1000)
        iomap = IOMap(mr, 0x40000000, allow_writes=False)
        parent = et.Element("parent")
        iomap.render(parent)
        iomap_elem = parent.find("iomap")
        assert iomap_elem.get("perms") == "r"

    def test_render_write_only(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x1000)
        iomap = IOMap(mr, 0x40000000, allow_reads=False)
        parent = et.Element("parent")
        iomap.render(parent)
        iomap_elem = parent.find("iomap")
        assert iomap_elem.get("perms") == "w"


class TestIOAddressSpace:
    def test_construction(self, sdf):
        ioas = IOAddressSpace(sdf, "test_ioas", "0x12345", "0x1")
        assert ioas.name == "test_ioas"
        assert ioas.peripheral_id == "0x12345"
        assert ioas.domain_id == "0x1"
        assert ioas.iomaps == set()

    def test_add_io_map(self, sdf):
        mr = MemoryRegion(sdf, "test", 0x1000)
        iomap = IOMap(mr, 0x40000000)
        ioas = IOAddressSpace(sdf, "test_ioas", "0x12345", "0x1")
        ioas.add_io_map(iomap)
        assert iomap in ioas.iomaps

    def test_render_with_iomaps(self, sdf):
        mr = MemoryRegion(sdf, "test_mr", 0x1000)
        iomap = IOMap(mr, 0x40000000, allow_writes=False)
        ioas = IOAddressSpace(sdf, "test_ioas", "0x12345", "0x1")
        ioas.add_io_map(iomap)
        root = et.Element("system")
        ioas.render(root)
        ioas_elem = root.find("io_address_space")
        assert ioas_elem is not None
        assert ioas_elem.get("name") == "test_ioas"
        assert ioas_elem.get("peripheral_id") == "0x12345"
        assert ioas_elem.get("domain_id") == "0x1"
        iomap_elem = ioas_elem.find("iomap")
        assert iomap_elem is not None
        assert iomap_elem.get("mr") == "test_mr"
        assert iomap_elem.get("iovaddr") == "0x40000000"
        assert iomap_elem.get("perms") == "r"

    def test_render_no_iomaps(self, sdf):
        ioas = IOAddressSpace(sdf, "test_ioas", "0x12345", "0x1")
        root = et.Element("system")
        ioas.render(root)
        ioas_elem = root.find("io_address_space")
        assert ioas_elem is not None
        assert ioas_elem.find("iomap") is None

    def test_render_sorted_by_iovaddr(self, sdf):
        ioas = IOAddressSpace(sdf, "test_ioas", "0x12345", "0x1")
        for i, iovaddr in enumerate([0x50000000, 0x30000000, 0x40000000]):
            ioas.add_io_map(IOMap(MemoryRegion(sdf, f"mr{i}", 0x1000), iovaddr))
        root = et.Element("system")
        ioas.render(root)
        rendered = [e.get("iovaddr") for e in root.iter("iomap")]
        assert rendered == ["0x30000000", "0x40000000", "0x50000000"]


class TestIOMapOverlap:
    @pytest.fixture
    def ioas(self, sdf):
        ioas = IOAddressSpace(sdf, "test_ioas", "0x12345", "0x1")
        ioas.add_io_map(IOMap(MemoryRegion(sdf, "existing", 0x2000), 0x40002000))
        return ioas

    def test_iomap_size_and_end(self, sdf):
        iomap = IOMap(MemoryRegion(sdf, "mr", 0x3000), 0x40000000)
        assert iomap.size == 0x3000
        assert iomap.end_iovaddr == 0x40003000

    @pytest.mark.parametrize(
        "iovaddr, size",
        [
            (0x40001000, 0x2000),  # overlaps start
            (0x40003000, 0x2000),  # overlaps end
            (0x40002000, 0x2000),  # identical range
            (0x40003000, 0x1000),  # strictly inside
            (0x40001000, 0x4000),  # strictly contains
        ],
    )
    def test_overlap_rejected(self, sdf, ioas, iovaddr, size):
        new = IOMap(MemoryRegion(sdf, "new", size), iovaddr)
        with pytest.raises(RuntimeError, match="overlaps"):
            ioas.add_io_map(new)
        assert new not in ioas.iomaps

    @pytest.mark.parametrize("iovaddr", [0x40001000, 0x40004000])
    def test_touching_iomaps_allowed(self, sdf, ioas, iovaddr):
        ioas.add_io_map(IOMap(MemoryRegion(sdf, "new", 0x1000), iovaddr))
        assert len(ioas.iomaps) == 2

    def test_same_iomap_twice_rejected(self, ioas):
        existing = next(iter(ioas.iomaps))
        with pytest.raises(RuntimeError, match="twice"):
            ioas.add_io_map(existing)

    def test_same_range_in_different_spaces_allowed(self, sdf, ioas):
        # Each IO address space is separate, so the same iovaddr range is fine elsewhere.
        other = IOAddressSpace(sdf, "other_ioas", "0x6789", "0x2")
        other.add_io_map(IOMap(MemoryRegion(sdf, "new", 0x2000), 0x40002000))
        assert len(other.iomaps) == 1


@pytest.mark.parametrize(
    "a, b, expected",
    [
        ((0x0, 0x1000), (0x1000, 0x2000), False),  # touching
        ((0x1000, 0x2000), (0x0, 0x1000), False),  # touching, reversed
        ((0x0, 0x2000), (0x1000, 0x3000), True),  # partial
        ((0x0, 0x4000), (0x1000, 0x2000), True),  # containment
        ((0x1000, 0x2000), (0x0, 0x4000), True),  # contained
        ((0x0, 0x1000), (0x5000, 0x6000), False),  # disjoint
    ],
)
def test_ranges_overlap(a, b, expected):
    assert ranges_overlap(*a, *b) is expected


class TestMemoryRegionLargePageOptimisation:
    def test_small_region_not_rounded(self, sdf):
        """Regions that fit a single small page are left untouched."""
        mr = MemoryRegion(sdf, "small_mr", 0x1000)
        assert mr.size == 0x1000
        assert not mr.can_be_largepage_optimised()

    def test_large_virtual_region_rounded_to_large_page(self, sdf):
        mr = MemoryRegion(sdf, "big_mr", 0x21_0000)
        assert mr.size == 0x40_0000
        assert mr.paddr is None

    def test_exact_multiple_of_large_page_unchanged(self, sdf):
        mr = MemoryRegion(sdf, "exact_mr", 0x20_0000)
        assert mr.size == 0x20_0000

    def test_unaligned_paddr_not_optimised(self, sdf):
        """A fixed, unaligned paddr invalidates the optimisation."""
        mr = MemoryRegion(sdf, "unaligned_paddr_mr", 0x20_0000, paddr=0x8_0000_2000)
        assert mr.physical
        assert mr.size == 0x20_0000

    def test_rounding_prints_info(self, sdf, capsys):
        MemoryRegion(sdf, "big_mr", 0x20_0000)
        out = capsys.readouterr().out
        assert "rounded up to a LargePage boundary" in out

    def test_no_info_print_when_not_optimised(self, sdf, capsys):
        MemoryRegion(sdf, "small_mr", 0x1000)
        out = capsys.readouterr().out
        assert "rounded up to a LargePage boundary" not in out


class TestMapLargePageWarning:
    def test_warning_printed_for_unaligned_vaddr(self, sdf, capsys):
        """A map vaddr that isn't large-page aligned invalidates the optimisation."""
        mr = MemoryRegion(sdf, "big_mr", 0x20_0000)  # rounded up at construction
        Map(mr, 0x4000_2000, "rw")  # small-page aligned, not large-page aligned
        out = capsys.readouterr().out
        assert "could be optimised to a large page" in out
        assert str(0x4000_2000) in out  # message embeds the vaddr in decimal

    def test_no_warning_for_aligned_vaddr(self, sdf, capsys):
        mr = MemoryRegion(sdf, "big_mr", 0x20_0000)
        Map(mr, 0x4000_0000, "rw")  # large-page aligned
        out = capsys.readouterr().out
        assert "could be optimised to a large page" not in out

    def test_no_warning_for_small_region(self, sdf, capsys):
        mr = MemoryRegion(sdf, "small_mr", 0x1000)
        Map(mr, 0x4000_2000, "rw")
        out = capsys.readouterr().out
        assert "could be optimised to a large page" not in out


class TestMemoryStateConstraints:
    def test_memory_region_creation_fails_after_final(self, sdf):
        sdf.state = SystemState.FINAL
        with pytest.raises(
            AcaciaSystemError, match="System is finalised, cannot add Microkit objects!"
        ):
            MemoryRegion(sdf, "test", 0x1000)

    def test_map_creation_fails_after_final(self, sdf):
        # Setup: Create a region while allowed
        mr = MemoryRegion(sdf, "test", 0x1000)

        # Transition to FINAL
        sdf.state = SystemState.FINAL
        with pytest.raises(
            AcaciaSystemError, match="System is finalised, cannot add Microkit objects!"
        ):
            Map(mr, 0x40000000, "rw")

    def test_iomap_creation_fails_after_final(self, sdf):
        # Setup: Create a region while allowed
        mr = MemoryRegion(sdf, "test", 0x1000)

        # Transition to FINAL
        sdf.state = SystemState.FINAL
        with pytest.raises(
            AcaciaSystemError, match="System is finalised, cannot add Microkit objects!"
        ):
            IOMap(mr, 0x40000000)

    def test_io_address_space_creation_fails_after_final(self, sdf):
        sdf.state = SystemState.FINAL
        with pytest.raises(
            AcaciaSystemError, match="System is finalised, cannot add Microkit objects!"
        ):
            IOAddressSpace(sdf, "test_ioas", "0x12345", "0x1")
