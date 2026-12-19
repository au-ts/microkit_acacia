# Copyright 2026, UNSW
# SPDX-License-Identifier: BSD-2-Clause

from __future__ import annotations

import pathlib
import xml.etree.ElementTree as et
from enum import Enum
from typing import TYPE_CHECKING, List, Optional, Set

from .arch import Arch, ArchID
from .configstruct import ConfigStruct, ConfigStructResolver
from .dtb import DeviceTreeBlob
from .subsystem import Subsystem, SubsystemBuildError
from .util import require_positive

# To avoid circular imports, we only do a "real" import when type checking.
if TYPE_CHECKING:
    from acacia.channel import Channel
    from acacia.memory import IOAddressSpace, MemoryRegion
    from acacia.pd import ProtectionDomain


class AcaciaSystemError(RuntimeError): ...


class SystemState(Enum):
    """
    An Acacia system has a few states which progress linearly in this order:

        Specification : Metaprogram still adding new things / YAML being parsed
        Assembly: All things added, Acacia starts to put together subsystems
        Allocation: Subsystems assembled. Allocate final objects (unassigned paddrs)
        Final: Acacia is done. XML generated, ELFs patched, etc.
               Calling terminal actions no longer has an effect

    The specication stage is the most permissive, allowing users to manually assign
    sensitive things like map virtual addresses or channel IDs. Manual assignment of
    these properties (used commonly by clients of subsystems) is only safe here, since
    once subsystems build, it must be an invariant that automatic allocation always
    succeeds.

    The assembly state is triggered by calling a *terminal action* (write_xml_and_config(),
    render(), or private methods `_assemble()` / `_make_config_structs()`).

    Once in the final state, all subsystems are considered "finished" and Acacia no
    longer permits any changes to the system.
    """

    SPECIFICATION = 0
    ASSEMBLY = 1
    ALLOCATION = 2
    FINAL = 3


class System:
    """
    An Acacia Microkit system. This is the top-level container for any single Acacia invocation,
    encapsulating all Microkit primitives and instantiated subsystems for a single build.

    For end-users, the System is an object that is used to create most Microkit primitives and
    all Acacia subsystems.

    `System` exposes the two public terminal actions in Acacia:
    * `write_xml_and_config` -> For all subsystems, create data blobs for their `ConfigStruct`s
                                and generate a Microkit XML file. If specified, also copy ELFs
                                and patch them with objcopy.
    * `render()` -> Return the current XML of the system. This will trigger assembly, but doesn't
                    finalise the system.

    Calling either of these actions will cause the `System` to "assemble" ... this involves
    several internal steps, after which no further Microkit elements or subsystems can be
    instantiated. You can still modify configuration for existing elements until XML is
    generated.

    Assembly performs the following steps in the following order:
    1. Subsystem resolution. For each `Subsystem`, invoke their `build` method to finalise them.
    2. Auto-allocation. For Microkit objects like MRs, some work like assigning physical addresses
       can only happen after all subsystems are built. Currently, this only involves physical
       address allocation for physical MRs without a paddr.

    Both of these steps are completed strictly BEFORE generating config structs. This ensures that
    all addresses, IDs, etc. are evaluated before we try save configuration data.

    `dwarfdump_name` and `objcopy_name` select the LLVM tools used for config structs.
    """

    def __init__(
        self,
        sys_arch: Arch,
        paddr_top: int,
        dtb: Optional[DeviceTreeBlob] = None,
        dwarfdump_name: str = "llvm-dwarfdump",
        objcopy_name: str = "llvm-objcopy",
        build_dir: pathlib.Path = pathlib.Path("./"),
    ):
        # Physical MRs are allocated downwards from paddr_top, so it must be above zero.
        require_positive(paddr_top, "System paddr_top")
        self.arch = sys_arch
        self.paddr_top = paddr_top

        # The following lists contain all the Acacia bits that correspond to
        # XML elements rendered by `<system>`.
        # We store sets, not lists. No duplicates allowed!
        self._top_level_pds: Set["ProtectionDomain"] = set()  # No child PDs!
        self.mrs: Set["MemoryRegion"] = set()
        self.channels: Set["Channel"] = set()
        self.io_spaces: Set["IOAddressSpace"] = set()
        self.subsystems: List[Subsystem] = []
        self.freestanding_structs: Set[ConfigStruct] = set()
        self.state = SystemState.SPECIFICATION
        self.dtb = dtb
        self.dwarfdump_name = dwarfdump_name
        self.objcopy_name = objcopy_name
        # Set once XML is written
        # After this, patching would leave the XML pointing at the wrong ELFs!
        self.prog_images_final = False

        self.resolver = ConfigStructResolver(
            build_dir,
            endian="little",
            dwarfdump_name=self.dwarfdump_name,
            objcopy_name=self.objcopy_name,
        )

    @property
    def pds(self) -> Set["ProtectionDomain"]:
        """
        Every PD in the system, including child PDs.

        The internal PD list only contains the PDs the System renders directly, while
        children typically live inside their parent PDs. This property traverses the
        tree of PDs and includes their children.
        """
        pds: Set[ProtectionDomain] = set()
        to_check = list(self._top_level_pds)
        while to_check:
            pd = to_check.pop()
            pds.add(pd)
            to_check.extend(pd.children)
        return pds

    def add_freestanding_config_struct(self, c: ConfigStruct):
        """
        Add a ConfigStruct to the system outside of a subsystem. You should only use
        this in the event that you need to add a ConfigStruct in your metaprogram.

        Acacia will throw an exception if a ConfigStruct that belongs to a subsystem also
        was added here.

        ConfigStructs here must be top-level; i.e. it must point to a PD and not be nested
        in another ConfigStruct.
        """
        if self.state == SystemState.FINAL:
            raise AcaciaSystemError("Cannot add config structs to a finalised system!")
        if c.pd is None:
            raise ValueError("Freestanding config structs must have a target PD!")
        self.freestanding_structs.add(c)

    def _add_pd(self, pd: "ProtectionDomain"):
        self._top_level_pds.add(pd)

    def _add_channel(self, channel: "Channel"):
        self.channels.add(channel)

    def _add_memory_region(self, mr: "MemoryRegion"):
        self.mrs.add(mr)

    def _add_io_address_space(self, ios: "IOAddressSpace"):
        self.io_spaces.add(ios)

    def _add_subsystem(self, subsystem: Subsystem):
        if self.state != SystemState.SPECIFICATION:
            raise AcaciaSystemError(
                "Cannot add subsystems to System after the specification stage ends!"
            )
        self.subsystems.append(subsystem)

    def _assemble(self):
        """
        Run all automated connection steps.
        1. Resolve subsystems and connect their clients.
        2. Allocate any memory addresses that are not assigned yet,
        """
        # Set stage to ASSEMBLY to disable manual specification of vaddrs in memory.py
        # and IDs in pd.py
        self.state = SystemState.ASSEMBLY
        self.resolve_subsystems()

        # allocate AFTER subsystems are built to make sure we don't miss anything.
        # Set allocation stage ... currently unused.
        self.state = SystemState.ALLOCATION
        self._auto_allocate()

    def resolve_subsystems(self):
        """
        Construct all subsystems and their client connections.
        """
        for s in self.subsystems:
            try:
                print(f"Installing {s}...")
                if s.built:
                    print("\t...is already installed, skipping")
                    continue
                # Build subsystem and record entities
                s.build()
            except Exception as e:
                raise AcaciaSystemError(f"{s} failed to build!") from e

    def _auto_allocate(self):
        """
        Allocate all un-allocated memory and other resources which can be left
        blank for automatic assignment.

        Currently this only handles assigning paddrs to physical memory regions
        without explicit addresses.
        """
        # Filter out any MRs above paddr_top - this is needed for x86 systems, where paddrs can
        # correspond to higher memory than we safely allocate to automatically
        physical_mrs = [
            m
            for m in self.mrs
            if m.physical and (not m.paddr or m.paddr < self.paddr_top)
        ]
        used_range = [m for m in physical_mrs if m.paddr is not None]

        # Sort MRs by name to ensure consistency. Reverse since we pop from end
        to_alloc = sorted(
            [m for m in physical_mrs if m.paddr is None],
            key=lambda m: m.name,
            reverse=True,
        )
        while to_alloc:
            mr = to_alloc.pop()
            page_size_obj = mr.find_best_page_size()

            if not page_size_obj.addr_is_aligned(mr.size):
                raise RuntimeError(
                    f"Physical region {mr} has page-unaligned size {mr.size}!"
                )

            # (re)Sort used_range in descending order since we're allocating from top
            used_range = sorted(
                [m for m in physical_mrs if m.paddr is not None],
                key=lambda m: m.paddr,
                reverse=True,
            )

            if len(used_range) != 0:
                # we want to be as close to paddr_top as possible
                prev_page_start = self.paddr_top
                next_paddr = None

                for m in used_range:
                    # Check if we can fit in between the previous page,
                    # ensuring the end address is aligned
                    this_page_end = m.paddr + m.size
                    assert this_page_end <= prev_page_start
                    """
                    -----  paddr_top 0x1000_0000 (initial prev_page_start)
                    | b?|
                    |   |
                    |---|  end of a     -> 0x9999_9000
                    | a |                   (0x1000)
                    |---|  start of a   -> 0x9999_8000

                    important: paddrs are allocated from the top down, but MRs are allocated up!
                    we need to see if we can can fit our new mr between the end of the next
                    allocated MR and the prev_page_start.
                    """
                    candidate = page_size_obj.rounddown_to_page(
                        prev_page_start - mr.size
                    )
                    if candidate >= this_page_end:
                        # Fits, including padding needed for page alignment.
                        next_paddr = candidate
                        break
                    # move prev start to the start of this region if we don' fit
                    prev_page_start = m.paddr

                if next_paddr is None:
                    # No suitable gap found, place after the last allocated region's start, rounding down with page alignment.
                    next_paddr = page_size_obj.rounddown_to_page(
                        prev_page_start - mr.size
                    )

            else:
                next_paddr = page_size_obj.rounddown_to_page(self.paddr_top - mr.size)

            # Ensure final address is aligned
            assert page_size_obj.addr_is_aligned(next_paddr)
            if next_paddr < 0:
                raise RuntimeError(
                    f"System has run out of physical memory when allocating {mr}!"
                )
            mr._set_paddr(next_paddr)

    def render(self) -> et.Element:
        """
        Render the XML hierarchically for all Microkit elements in the system. All
        elements render themselves and their child elements. This is called automatically
        by `write_xml_and_config` and **shouldn't be called manually** unless you need the `ElementTree`
        for some unusual usage.

        You can safely call this method after calling write_xml_and_config to get the final
        XML element tree.

        This is a TERMINAL ACTION - it will cause this System to assemble itself and
        prevent any additional elements from being added to the system.

        Be warned that this method does NOT trigger config struct patching.
        """
        if not self.system_assembled:
            self._assemble()
        system = et.Element("system")

        # QoL: sort memory everything by name
        for mr in sorted(self.mrs, key=lambda m: m.name):
            mr.render(system)

        for ios in sorted(self.io_spaces, key=lambda i: i.name):
            ios.render(system)

        for pd in sorted(self._top_level_pds, key=lambda p: p.name):
            pd.render(system)

        # Arrange channels by PD names and IDs of both ends.
        # This ensures that channels that share a single PD are rendered deterministically.
        for ch in sorted(
            self.channels,
            key=lambda c: (
                c.end_a.pd.name,
                c.end_a.ch_id,
                c.end_b.pd.name,
                c.end_b.ch_id,
            ),
        ):
            ch.render(system)

        return system

    def find_type_size(self, target_file: str, type_name: str) -> int:
        return self.resolver.find_type_size(target_file, type_name)

    def _make_config_structs(
        self, dump: bool = False, patch_elfs: bool = True
    ):
        """
        For each subsystem, create config struct data blobs. If patch_elfs=True, also
        create copies of ELFs as needed and objcopy the data blobs into them.

        This is a TERMINAL ACTION - it will cause this System to assemble itself and
        prevent any additional elements from being added to the system.

        This should not be used directly, use `write_xml_and_config` instead.
        """
        # NOTE: this method exists to make help us test more granularly... I'm not
        # intending this to make write_xml_and_config a facade.
        if patch_elfs and self.prog_images_final:
            raise AcaciaSystemError(
                "Cannot patch ELFs if prog images are already finalised in XML!"
            )

        # Create config structs first
        if not self.system_assembled:
            self._assemble()

        ss_structs = []
        for s in self.subsystems:
            ss_structs.extend(s.generate_config_structs())

        # Freestanding structs should never also be in subsystems
        for f in self.freestanding_structs:
            if f in ss_structs:
                raise AcaciaSystemError(
                    f"{f} was simultaneously declared as freestanding "
                    "and in a subsystem!"
                )
        self.resolver.add_structs(ss_structs + list(self.freestanding_structs))

        # Resolve and create all will change the names of all prog images if patch_elfs=True
        if patch_elfs:
            self.prog_images_final = True
        self.resolver.resolve_and_create_all(dump, patch_elfs)

    def write_xml_and_config(
        self,
        xml_path: pathlib.Path,
        dump: bool = False,
        patch_elfs: bool = True,
    ) -> et.Element:
        """
        Write a Microkit XML file to `xml_path` and emit all config structs
        to build_dir, returning the XML element tree that was written to
        `xml_path`. This makes .data blobs for each config struct and also
        creates patched ELF copies if `patch_elfs=True`.

        For debugging purposes, set `dump=True` to generate a human-readable JSON file
        named identically to each config data blob.

        Copying ELFS necessitates updating the `.prog_image` of every PD patched, since
        the original prog_image no longer points to the ELF we updated.
        We name copies as `<ELF name>_<id(pd)>.elf`.
        PDs without config structs keep their original `prog_image`.

        This is a TERMINAL ACTION - it will cause this System to assemble itself and
        prevent any additional elements from being added to the system. The system
        will be in the FINAL state after this and Acacia will disallow further changes.
        """
        if self.state == SystemState.FINAL:
            raise AcaciaSystemError("Cannot write XML and config multiple times!")

        self._make_config_structs(dump=dump, patch_elfs=patch_elfs)

        # XML
        xml = self.render()
        et.indent(xml, level=0)

        tree = et.ElementTree(xml)
        et.indent(tree, space="    ", level=0)
        tree.write(xml_path, encoding="utf-8", xml_declaration=True)

        # Mark state as FINAL and set prog images as final... we are done!
        # The XML is written, so we gate any changes to it. I.e. no patching
        # config structs after writing XML sans patching.
        self.state = SystemState.FINAL
        self.prog_images_final = True
        return xml

    @property
    def microkit_alloc_allowed(self) -> bool:
        """
        Return True if allocating Microkit objects is allowed.
        I.e. has the system fully finished assembling and has made
        XML or config structs?

        This is intended to be used only by Acacia Microkit elements (MRs, PDs,
        channels, etc.) internally.
        """
        return not self.system_assembled

    @property
    def manual_alloc_allowed(self) -> bool:
        """
        Return True if it is safe to manually allocate vaddrs, IDs for channels/irqs/
        ioports/children, etc. or anything else that may conflict with automatic allocation
        when assembling subsystems.

        We only allow these things before the assembly phase as this prevents a lot of complexity.
        We want to be able to eagerly auto-allocate such things when making client connections
        since this removes a lot of possible foot guns.
        """
        return self.state == SystemState.SPECIFICATION

    @property
    def system_assembled(self) -> bool:
        """
        Return true if the assembly stage is completed.
        """
        return self.state not in (SystemState.SPECIFICATION, SystemState.ASSEMBLY)

    def __repr__(self) -> str:
        return (
            f"<acacia.system.System({self.arch}, paddr_top={hex(self.paddr_top)})"
            f" @ {hex(id(self))}>"
        )
