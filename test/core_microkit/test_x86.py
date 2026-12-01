# Copyright 2026, UNSW
# SPDX-License-Identifier: BSD-2-Clause

import pytest
import xml.etree.ElementTree as et
from acacia.x86 import IOPort
from acacia.irq import IrqIoapic, IrqMsi


class TestIrqIoapic:
    def test_initialization(self):
        irq = IrqIoapic(
            ioapic_id=0,
            pin=4,
            vector=32,
            trigger=IrqIoapic.Trigger.EDGE,
            polarity=IrqIoapic.Polarity.ACTIVEHIGH,
        )
        assert irq.pin == 4
        assert irq.vector == 32
        assert irq.irq == 0  # ioapic_id stored in irq field
        assert irq.trigger == IrqIoapic.Trigger.EDGE

    def test_number_raises(self):
        irq = IrqIoapic(0, 4, 32)
        with pytest.raises(RuntimeError, match="IOAPIC IRQ"):
            _ = irq.number

    def test_render_without_id_raises(self):
        irq = IrqIoapic(0, 4, 32)
        with pytest.raises(RuntimeError, match="ID must be set"):
            irq.render(et.Element("parent"))

    def test_render_basic(self):
        irq = IrqIoapic(0, 4, 32)
        irq.id = 1
        parent = et.Element("parent")
        irq.render(parent)
        irq_elem = parent.find("irq")
        assert irq_elem.get("pin") == "4"
        assert irq_elem.get("vector") == "32"
        assert irq_elem.get("id") == "1"
        assert irq_elem.get("ioapic") == "0"

    def test_render_with_trigger(self):
        irq = IrqIoapic(0, 4, 32, trigger=IrqIoapic.Trigger.LEVEL)
        irq.id = 1
        parent = et.Element("parent")
        irq.render(parent)
        irq_elem = parent.find("irq")
        assert irq_elem.get("trigger") == "level"


class TestIrqMsi:
    def test_initialization(self):
        irq = IrqMsi(pci_bus=0, pci_device=3, pci_func=0, vector=64, handle=0)
        assert irq.pci_bus == 0
        assert irq.pci_device == 3
        assert irq.vector == 64
        assert irq.irq == 0  # handle stored in irq field

    def test_number_raises(self):
        irq = IrqMsi(0, 3, 0, 64, 0)
        with pytest.raises(RuntimeError, match="MSI IRQ"):
            _ = irq.number

    def test_trigger_raises(self):
        irq = IrqMsi(0, 3, 0, 64, 0)
        with pytest.raises(RuntimeError, match="MSI IRQ"):
            _ = irq.trigger

    def test_render_without_id_raises(self):
        irq = IrqMsi(0, 3, 0, 64, 0)
        with pytest.raises(RuntimeError, match="ID must be set"):
            irq.render(et.Element("parent"))

    def test_render(self):
        irq = IrqMsi(0, 3, 0, 64, 0)
        irq.id = 2
        parent = et.Element("parent")
        irq.render(parent)
        irq_elem = parent.find("irq")
        assert irq_elem.get("pcidev") == "0:3.0"
        assert irq_elem.get("vector") == "64"
        assert irq_elem.get("handle") == "0"
        assert irq_elem.get("id") == "2"


class TestIOPort:
    def test_initialization(self):
        ioport = IOPort(addr=0x3F8, size=0x8)
        assert ioport.addr == 0x3F8
        assert ioport.size == 0x8

    def test_render_without_id_raises(self):
        ioport = IOPort(0x3F8, 0x8)
        with pytest.raises(RuntimeError, match="ID must be set"):
            ioport.render(et.Element("parent"))

    def test_render(self):
        ioport = IOPort(0x3F8, 0x8)
        ioport.id = 3
        parent = et.Element("parent")
        ioport.render(parent)
        iop_elem = parent.find("ioport")
        assert iop_elem.get("id") == "3"
        assert iop_elem.get("addr") == "1016"
        assert iop_elem.get("size") == "8"

    def test_end(self):
        assert IOPort(0x3F8, 0x8).end == 0x400

    def test_range_past_io_space_raises(self):
        with pytest.raises(ValueError, match="exceeds"):
            IOPort(0xFFFF, 2)

    def test_range_ending_at_io_space_top(self):
        assert IOPort(0xFFFF, 1).end == 0x10000

    @pytest.mark.parametrize(
        "a, b, expected",
        [
            ((0x3F8, 8), (0x3F8, 8), True),  # identical
            ((0x3F8, 8), (0x3FF, 1), True),  # last port shared
            ((0x3F8, 8), (0x3F0, 9), True),  # first port shared
            ((0x3F0, 0x20), (0x3F8, 8), True),  # contains
            ((0x3F8, 8), (0x400, 8), False),  # adjacent above
            ((0x3F8, 8), (0x3F0, 8), False),  # adjacent below
        ],
    )
    def test_overlaps(self, a, b, expected):
        x, y = IOPort(*a), IOPort(*b)
        assert x.overlaps(y) is expected
        assert y.overlaps(x) is expected
