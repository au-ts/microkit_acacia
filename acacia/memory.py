# Copyright 2026, UNSW
# SPDX-License-Identifier: BSD-2-Clause

import xml.etree.ElementTree as et
from typing import Optional, Set, Union

from .arch import LargePage, PageSize, SmallPage
from .system import AcaciaSystemError, System
from .util import require_non_negative, require_positive


def ranges_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """
    Return True if the half-open address ranges [a_start, a_end) and [b_start, b_end)
    overlap. Ranges that only touch (one ends where the other starts) do not overlap.
    """
    return a_start < b_end and b_start < a_end


class MemoryRegion:
    """
    A Microkit MemoryRegion (MR) as represented in Acacia.

    https://docs.sel4.systems/projects/microkit/manual/latest/#mr

    Instantiating this class immediately adds it to the `System`, meaning that it
    will be in the XML when generated.

    Unlike in the raw Microkit, MemoryRegions in Acacia have some additional features
    for convenience and preventing programming errors.
    * `cached` flag: rather than needing to hope all `Maps` are have a matching `cached` state,
                Acacia sets it at MR granularity. If true, all Maps of this MR are cached.
    * Large-page optimisation: if a MR is large enough to fit in large pages, it will have
      its size rounded up to a large page boundary to let Microkit create it as a large page
      mapping.
    * Automatic physical address allocation: an Acacia MR can be marked as physical without
      a defined paddr. If this is the case, a paddr will be allocated as the final step before
      creating ConfigStructs or generating XML (terminal steps).
    """

    def __init__(
        self,
        sdf: System,
        name: str,
        size: int,
        paddr: Optional[int] = None,
        cached: bool = True,
        physical: bool = False,
        prefill_bootinfo: Optional[str] = None,
        prefill_path: Optional[str] = None,
    ):
        # Sanity: check that system is not final. We don't allow allocation of any type
        #         once the system is assembled, or we risk failing to include things in
        #         the XML!
        if not sdf.microkit_alloc_allowed:
            raise AcaciaSystemError("System is finalised, cannot add Microkit objects!")

        self.name = name
        require_positive(size, "MemoryRegion size")
        if not sdf.arch.addr_is_page_aligned(size):
            raise ValueError("MemoryRegion size must be a multiple of a page size!")
        self.size = size
        if paddr is not None:
            require_non_negative(paddr, "MemoryRegion paddr")
            physical = True
        self.paddr = paddr
        self.physical = physical
        self.cached = cached
        self.sdf = sdf
        self.prefill_bootinfo = prefill_bootinfo
        self.prefill_path = prefill_path

        # If a page is > 2Mebibyte, round up to 2Mebibyte. This allows Microkit to optimise by creating
        # MRs and maps as large pages
        if self.can_be_largepage_optimised():
            # TODO: replace with logging module
            print(
                f"INFO: {self} of size {self.size} is being rounded up to a LargePage boundary"
            )
            self.size = sdf.arch.roundup_to_page(self.size, LargePage)
            print(f"INFO: new size: {self.size}")

        # Allocate ourselves to SDF
        self.sdf._add_memory_region(self)

    def can_be_largepage_optimised(self) -> bool:
        """
        Return True if Microkit could optimise this MR to a large page.
        NOTE: Microkit will only actually do this if all mappings are large-page aligned.
        """
        if self.find_best_page_size() == SmallPage:
            return False
        # if paddr isn't set yet, it technically COULD still be optimised when set,
        # as long as the paddr is eventually set to a page aligned address.
        return self.paddr is None or LargePage.addr_is_aligned(self.paddr)

    def _set_paddr(self, paddr: int) -> Optional[int]:
        """
        Set the paddr for this MR if it wasn't set already.
        """
        require_non_negative(paddr, "MemoryRegion paddr")
        if self.paddr is not None:
            return None  # nothing to do if already assigned or virtual
        if not self.physical:
            raise RuntimeError("Cannot set paddr on a virtual MemoryRegion!")

        self.paddr = paddr
        return self.paddr

    def find_best_page_size(self) -> PageSize:
        """
        Return the PageSize this region fits in best, based on the system architecture.
        This is a convenience wrap around Arch.determine_region_page_size.
        """
        return self.sdf.arch.determine_region_page_size(self.size)

    def render(self, system_root: et.Element):
        mr = et.SubElement(system_root, "memory_region")
        mr.set("name", self.name)
        mr.set("size", hex(self.size))
        if self.paddr is not None:
            mr.set("phys_addr", hex(self.paddr))
        if self.prefill_bootinfo is not None:
            mr.set("prefill_bootinfo", self.prefill_bootinfo)
        if self.prefill_path is not None:
            mr.set("prefill_path", str(self.prefill_path))

    def __repr__(self) -> str:
        props: list[tuple[str, object]] = [
            ("paddr", self.paddr if self.paddr is not None else "unassigned"),
            ("phys", self.physical),
            ("cached", self.cached),
            ("prefill_bootinfo", self.prefill_bootinfo),
            ("prefill_path", self.prefill_path),
        ]

        # Flatten into list of [0] = [1]
        props_flat = [f"{a}={b!s}" for a, b in props]

        return f"<MemoryRegion '{self.name}' of size {hex(self.size)}: {', '.join(props_flat)}>"


class Map:
    """
    A mapping of a MemoryRegion into a PD or VM. This places the MR into the virtual address
    space of the target with a given set of permissions.

    If the underlying MR could be optimised to a large page by Microkit but the virtual address
    given isn't large-page aligned, a warning will be printed.

    You do not need to manually allocate Maps if you do not care about the virtual address, use
    `Entity.create_automap()` (on PDs or VMs) to automatically assign one. This will automatically
    align the assigned virtual address to a large or huge page boundary to enable optimisations.
    """

    class Permissions:
        """
        Access permissions for a `Map`: any combination of read, write and execute,
        except write-only.

        You may optionally construct this class with a string rather than specifying r/w/x as bools.

        I.e. `p = Map.Permissions("rw")` instead of `p = Map.Permissions(r=True, w=True)`.

        Instances are immutable and compare equal if their flags match.
        """

        r: bool
        w: bool
        x: bool

        def __init__(
            self,
            perms: Optional[str] = None,
            *,
            r: Optional[bool] = None,
            w: Optional[bool] = None,
            x: Optional[bool] = None,
        ):
            flags = (r, w, x)
            if perms is not None:
                if any(f is not None for f in flags):
                    raise TypeError(
                        "Give Permissions either a string or r/w/x flags, not both!"
                    )
                if not isinstance(perms, str):
                    raise TypeError(
                        f"Permissions string must be a str, not {type(perms).__name__}!"
                    )
                perms = perms.lower()
                # "nothing but r, w, and x please"
                if not set(perms) <= set("rwx"):
                    raise ValueError(
                        "Only r, w, and x are valid permissions string members!"
                    )
                r, w, x = ("r" in perms), ("w" in perms), ("x" in perms)
            else:
                for name, f in zip("rwx", flags):
                    if f is not None and not isinstance(f, bool):
                        raise TypeError(
                            f"Permission flag {name} must be a bool, not {type(f).__name__}!"
                        )
                r, w, x = (bool(f) for f in flags)

            # Write-only is invalid in Microkit
            if w and not r and not x:
                raise ValueError("Cannot define write-only pages!")

            self.r = r
            self.w = w
            self.x = x

        def __eq__(self, other) -> bool:
            if not isinstance(other, Map.Permissions):
                return NotImplemented
            return (self.r, self.w, self.x) == (other.r, other.w, other.x)

        def __str__(self):
            # "if [r,w,x] in thing, include corresponding char"
            return "".join(
                [e[1] for e in zip([self.r, self.w, self.x], ["r", "w", "x"]) if e[0]]
            )

        def __repr__(self) -> str:
            return str(self)

    def __init__(
        self,
        mr: MemoryRegion,
        vaddr: int,
        permissions: Union[Permissions, str],
        setvar_vaddr: Optional[str] = None,
    ):
        self.mr = mr

        # Sanity: check that system is not final. We don't allow allocation of any type
        #         once the system is assembled, or we risk failing to include things in
        #         the XML!
        if not mr.sdf.microkit_alloc_allowed:
            raise AcaciaSystemError("System is finalised, cannot add Microkit objects!")

        require_non_negative(vaddr, "Map vaddr")
        if not mr.sdf.arch.addr_is_page_aligned(vaddr):
            raise RuntimeError(f"{vaddr} of map is not page aligned, invalid!")

        if not isinstance(permissions, Map.Permissions):
            permissions = Map.Permissions(permissions)
        self.perms = permissions
        self.setvar_vaddr = setvar_vaddr
        if mr.can_be_largepage_optimised() and not LargePage.addr_is_aligned(vaddr):
            # TODO: replace with logging module
            print(
                f"WARNING: Map of {mr} could be optimised to a large page if {vaddr} was aligned"
            )
        self.vaddr = vaddr

    @property
    def size(self):
        return self.mr.size

    def render(self, parent: et.Element) -> et.Element:
        """
        Render the Map to XML elements. This is called automatically by Acacia and shouldn't
        need to be used directly under normal circumstances.
        """
        map = et.SubElement(parent, "map")
        map.set("mr", self.mr.name)
        map.set("vaddr", hex(self.vaddr))
        map.set("perms", str(self.perms))
        if not self.mr.cached:
            map.set("cached", "false")
        if self.setvar_vaddr is not None:
            map.set("setvar_vaddr", str(self.setvar_vaddr))
        return map

    @property
    def end_vaddr(self) -> int:
        """
        Return the address where this map ends.
        """
        return self.vaddr + self.size

    def vaddr_in_map(self, vaddr: int) -> bool:
        """
        Return True if a given address is in the bounds of this Map.
        """
        return vaddr >= self.vaddr and vaddr < self.end_vaddr

    def __repr__(self) -> str:
        return f"<Map @ {hex(self.vaddr)} ({self.perms}) of {self.mr}>"


class IOMap:
    """
    Representation of a Microkit io map: a mapping of a MemoryRegion to an IOAddressSpace.

    This works very similarly to a Map, but is for IOMMU mappings.

    NOTE: this currently lacks some of the features of `Map`.
    https://github.com/au-ts/microkit_acacia/issues/34
    """

    def __init__(
        self,
        mr: MemoryRegion,
        iovaddr: int,
        allow_reads: bool = True,
        allow_writes: bool = True,
    ):
        # Sanity: check that system is not final. We don't allow allocation of any type
        #         once the system is assembled, or we risk failing to include things in
        #         the XML!
        if not mr.sdf.microkit_alloc_allowed:
            raise AcaciaSystemError("System is finalised, cannot add Microkit objects!")

        require_non_negative(iovaddr, "IOMap iovaddr")

        self.mr = mr
        self.iovaddr = iovaddr
        self.allow_reads = allow_reads
        self.allow_writes = allow_writes
        if not allow_reads and not allow_writes:
            # Error here to prevent confusing bugs
            raise ValueError("IOMaps cannot be unreadable and unwritable!")

    def render(self, parent: et.Element) -> et.Element:
        iomap = et.SubElement(parent, "iomap")
        iomap.set("mr", self.mr.name)
        iomap.set("iovaddr", hex(self.iovaddr))
        perms_str = "".join(
            [
                e[1]
                for e in zip([self.allow_reads, self.allow_writes], ["r", "w"])
                if e[0]
            ]
        )
        iomap.set("perms", perms_str)
        return iomap

    @property
    def size(self) -> int:
        return self.mr.size

    @property
    def end_iovaddr(self) -> int:
        """
        Return the IO address where this mapping ends (exclusive).
        """
        return self.iovaddr + self.size

    @property
    def perms(self) -> str:
        base = ""
        if self.allow_reads:
            base += "r"
        if self.allow_writes:
            base += "w"
        return base

    def __repr__(self) -> str:
        return f"<IOMap @ {hex(self.iovaddr)} ({self.perms}) of {self.mr}>"


class IOAddressSpace:
    """
    Representation of a Microkit io space (i.e. an IOMMU protected device address space).
    https://docs.sel4.systems/projects/microkit/manual/latest/#io_address_space
    """

    def __init__(self, sdf: System, name: str, peripheral_id: str, domain_id: str):
        # Sanity: check that system is not final. We don't allow allocation of any type
        #         once the system is assembled, or we risk failing to include things in
        #         the XML!
        if not sdf.microkit_alloc_allowed:
            raise AcaciaSystemError("System is finalised, cannot add Microkit objects!")

        self.sdf = sdf
        self.name = name
        self.peripheral_id = peripheral_id
        self.domain_id = domain_id
        self.iomaps: Set[IOMap] = set()
        self.sdf._add_io_address_space(self)

    def _find_overlapping_io_map(self, start: int, end: int) -> Optional[IOMap]:
        for m in self.iomaps:
            if ranges_overlap(start, end, m.iovaddr, m.end_iovaddr):
                return m
        return None

    def add_io_map(self, iomap: IOMap):
        if iomap in self.iomaps:
            raise RuntimeError(f"Cannot add {iomap} to {self} twice!")
        overlapping = self._find_overlapping_io_map(iomap.iovaddr, iomap.end_iovaddr)
        if overlapping is not None:
            raise RuntimeError(
                f"IOMap {iomap} cannot be added to {self} as it overlaps with {overlapping}!"
            )
        self.iomaps.add(iomap)

    def render(self, system_root: et.Element) -> et.Element:
        ioas = et.SubElement(system_root, "io_address_space")
        ioas.set("name", self.name)
        ioas.set("peripheral_id", self.peripheral_id)
        ioas.set("domain_id", self.domain_id)
        for iomap in sorted(self.iomaps, key=lambda m: m.iovaddr):
            iomap.render(ioas)
        return ioas

    def __repr__(self) -> str:
        return (
            f"<IOAddressSpace '{self.name}' @ domain={self.domain_id} for "
            f"peripheral={self.peripheral_id}>"
        )
