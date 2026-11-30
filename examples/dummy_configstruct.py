# Copyright 2026, UNSW
# SPDX-License-Identifier: BSD-2-Clause

import os
import pathlib
from typing import Optional, List
from acacia import (
    ProtectionDomain,
    Subsystem,
    SubsystemBuildError,
    Channel,
    Map,
    MemoryRegion,
    System,
    SchedulingProperties,
    ConfigStruct,
    ConfigStructResolver,
)
from acacia.arch import aarch64
from acacia.configstruct import find_ctype_by_name
from acacia.irq import IRQ, ConventionalIRQ
from acacia.subsystem import build_hook

DEVICE_MAGIC_LEN = 5
DEVICE_MAX_REGIONS = 64
DEVICE_MAX_IRQS = 64


# these factory functions mirror the sDDF ones!
def RegionResourceFactory(map: "Map", section_name: Optional[str] = None):
    fields = {"vaddr": map.vaddr, "size": map.mr.size}
    return ConfigStruct(
        fields, type_name="region_resource_t", section_name=section_name
    )


def DeviceRegionResourceFactory(region: ConfigStruct, io_addr: int):
    fields = {"region": region, "io_addr": io_addr}
    return ConfigStruct(fields, "device_region_resource_t")


def DeviceIRQResourceFactory(id: int):
    fields = {"id": id}
    return ConfigStruct(fields, "device_irq_resource_t")


def DeviceResourcesFactory(
    magic_str: str,
    maps: List["Map"],
    irq_ids: List[int],
    target_file: str,
    section_name="device_resources",
):
    region_structs = []
    for m in maps:
        if m.mr.paddr is None:
            raise ValueError("Device region map has no physical address")
        region_structs.append(
            DeviceRegionResourceFactory(RegionResourceFactory(m), m.mr.paddr)
        )
    irq_structs = [DeviceIRQResourceFactory(i) for i in irq_ids]
    fields = {
        "magic": magic_str,
        "num_regions": len(region_structs),
        "num_irqs": len(irq_structs),
        "regions": region_structs,
        "irqs": irq_structs,
    }
    return ConfigStruct(
        fields,
        "device_resources_t",
        section_name=section_name,
        target_file=target_file,
    )


class DummyI2C(Subsystem):
    def __init__(self, sdf: System, irq_type=ConventionalIRQ):
        super().__init__(sdf, "i2c")
        self.driver = None
        self.sdf = sdf
        self.magic = "i2c"
        self.irq_type = irq_type
        self.construct_infrastructure(200)

    @build_hook
    def connect_clients(self):
        assert self.driver is not None
        # Clients are connected with a channel allowing PPs and nothing else
        for c in self.clients:
            if c.priority >= self.driver.priority:
                raise SubsystemBuildError(
                    f"Client {c} has a priority higher "
                    f"than driver's ({self.driver.priority})!"
                )
            # Make channel
            ch = Channel(
                self.sdf,
                Channel.End(c, can_notify=False, can_pp=True),
                Channel.End(self.driver, can_notify=False, can_pp=False),
            )

    def construct_infrastructure(self, driver_prio: int):
        # Make driver
        self.driver = ProtectionDomain(
            self.sdf,
            "i2c_driver",
            "i2c_driver.elf",
            scheduling=SchedulingProperties(driver_prio, passive=True),
        )

        dev_mem = MemoryRegion(self.sdf, "i2c_ctrl", 0x1000, paddr=0x37370000)
        dev_mem_map = Map(dev_mem, 0x10000000, Map.Permissions(r=True, w=True))
        self.dev_mem = dev_mem_map
        self.driver.add_map(dev_mem_map)

        dev_irq = self.irq_type(1, IRQ.Trigger.EDGE)
        self.irq_id = self.driver.add_irq(dev_irq)

    def generate_config_structs(self):
        # This is just for testing, so we take the laziest option.
        # 1. driver just needs resources, ignore real config structs
        # 2. clients just get their config struct
        devresource = DeviceResourcesFactory(
            self.magic, [self.dev_mem], [self.irq_id], self.driver.prog_image
        )
        print(f"dev = {devresource}")

        # clients just need a trivial config struct with channel
        def client_struct_factory(client_pd, n):
            end = next(x.end_a for x in self.channels if x.end_a.pd is client_pd)
            ch_id = end.ch_id
            fields = {"driver_id": ch_id}
            return ConfigStruct(
                fields,
                "i2c_client_config_t",
                "i2c_client_config",
                client_pd.prog_image,
            )

        # client_structs = [client_struct_factory(c,n) for n,c in enumerate(self.clients)]
        client_structs = []
        return [devresource] + client_structs


sdf = System(aarch64, paddr_top=0x100000000)

i2c = DummyI2C(sdf)
client1 = ProtectionDomain(sdf, "client1", "client1.elf", priority=1)
client2 = ProtectionDomain(sdf, "client2", "client2.elf", priority=1)
client3 = ProtectionDomain(sdf, "client3", "client3.elf", priority=1)

# Add a channel between two of the clients to check that channel mapping is correct.
# Clients 1 and 2 should have a configstruct with driver_id = 1
ch12 = Channel(
    sdf,
    Channel.End(client1, can_notify=True, can_pp=False),
    Channel.End(client2, can_notify=True, can_pp=False),
)

for c in [client1, client2, client3]:
    i2c.add_client(c)

sdf.assemble()

# Config struct target files are resolved against the current directory, as they are when
# Acacia runs from an sDDF build directory. Run from the prebuilt ELFs' directory so this
# example works wherever it is launched from.
os.chdir(pathlib.Path(__file__).resolve().parent / "dummy_configstruct_build")

structs = i2c.generate_config_structs()
r = ConfigStructResolver(pathlib.Path("."))
for s in structs:
    print(s)
    r.add_struct(s)

# Look up the driver's resource struct type in its DWARF
print("DWARF type matching config of dummy i2c driver:")
driver_ctype = find_ctype_by_name(
    r.files[structs[0].target_file], structs[0].type_name
)
print(driver_ctype)

# try find i2c configs structs
sdf.make_config_structs(pathlib.Path("."))
