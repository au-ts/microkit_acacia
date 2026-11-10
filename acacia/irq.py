# Copyright 2026, UNSW
# SPDX-License-Identifier: BSD-2-Clause

import xml.etree.ElementTree as et
from abc import ABC, abstractmethod, abstractproperty
from enum import Enum
from typing import Optional

from .util import require_non_negative

# Note: x86 IRQ types are in x86.py


class IRQ:
    """
    A base type representing all interrupts in Microkit systems. This type should
    not be used directly, all "real" interrupts are subclasses of it.

    IRQs must be `added` to a ProtectionDomain in order to have any effect.


    Similarly to channel end IDs, an explicit ID may be optionally
    given when constructing this class. If it is not given, it will be automatically
    assigned when adding it to a ProtectionDomain.

    If using this class in a subsystem build hook, you should NEVER manually assign IDs.

    Note: it is possible for explicitly assigned IDs to clash (possibly with automatically
          -generated ones!). In almost all cases, you should use automatic allocation.
    """

    class Trigger(Enum):
        EDGE = 1
        LEVEL = 2
        EDGE_FALLING = 3
        LEVEL_LOW = 4

        def __str__(self):
            return {self.EDGE: "edge", self.LEVEL: "level",
                    self.EDGE_FALLING: "edge-falling", self.LEVEL_LOW: "level-low"}[self]

    def __init__(self, irq: int, id: Optional[int] = None):
        if id is not None:
            require_non_negative(id, "IRQ id")
        self.id = id
        self.irq = irq

    @abstractproperty
    def number(self):
        pass

    @abstractproperty
    def trigger(self):
        pass

    @abstractmethod
    def render(self, parent: et.Element):
        pass


class ConventionalIRQ(IRQ):
    """
    IRQs on ARM and RISC-V machines. These have a trigger mode and an ID which may be specified.
    If the ID is not explicitly specified, it will be automatically allocated from the pool of
    available IDs in the PD upon calling `add_irq()`.

    Similarly to `Channel` IDs, manually assigned IDs may conflict with automatically assigned
    ones. In the future we may change automatic assignment to only happen after all manual
    assignment is complete.

    If using this class in a subsystem build hook, you should NEVER manually assign IDs.
    """

    def __init__(self, irq_num: int, trigger: IRQ.Trigger, id: Optional[int] = None, source: Optional[int] = None):
        require_non_negative(irq_num, "IRQ number")     
        super().__init__(irq_num, id=id)
        self.irq_num = irq_num
        self._trigger = trigger
        self.source = source

    def render(self, parent: et.Element):
        if self.id is None:
            raise RuntimeError("ID must be set before rendering an IRQ!")
        irq = et.SubElement(parent, "irq")
        irq.set("irq", str(self.irq_num))
        irq.set("id", str(self.id))
        irq.set("trigger", str(self.trigger))
        if self.source is not None:
            irq.set("source", str(self.source))

    @property
    def number(self):
        return self.irq_num

    @property
    def trigger(self):
        return self._trigger

    def __repr__(self) -> str:
        return f"<ConventionalIRQ #{self.number} {self.trigger} trigger>"


class IrqIoapic(IRQ):
    """
    An x86 I/O APIC IRQ. Like conventional IRQs, these have a unique identifier, which here
    is the CPU vector the interrupt is delivered to. They also carry the interrupt’s source:
    which I/O APIC chip and pin it comes from.

    Similarly to `Channel` IDs, manually assigned IDs may conflict with automatically assigned
    ones. In the future we may change automatic assignment to only happen after all manual
    assignment is complete.

    If using this class in a subsystem build hook, you should NEVER manually assign IDs.
    """

    class Polarity(Enum):
        ACTIVEHIGH = "high"
        ACTIVELOW = "low"

        def __str__(self):
            return str(self.value)

    def __init__(
        self,
        ioapic_id: int,
        pin: int,
        vector: int,
        trigger: Optional[IRQ.Trigger] = None,
        polarity: Optional[Polarity] = None,
        id: Optional[int] = None,
    ):
        require_non_negative(ioapic_id, "IOAPIC id")
        require_non_negative(pin, "IOAPIC pin")
        require_non_negative(vector, "IRQ vector")
        super().__init__(ioapic_id, id=id)
        self.pin = pin
        self.vector = vector
        self._trigger = trigger
        self.polarity = polarity

    # TODO: test this is correct
    def render(self, parent: et.Element):
        if self.id is None:
            raise RuntimeError("ID must be set before rendering an IRQ!")
        irq = et.SubElement(parent, "irq")
        irq.set("pin", str(self.pin))
        irq.set("vector", str(self.vector))
        irq.set("id", str(self.id))
        if self.irq is not None:
            irq.set("ioapic", str(self.irq))
        if self._trigger is not None:
            irq.set("trigger", self._trigger.name.lower())
        if self.polarity is not None:
            irq.set("polarity", self.polarity.value.lower())

    @property
    def number(self):
        raise RuntimeError("Number called on IOAPIC IRQ - invalid!")

    @property
    def trigger(self):
        return self._trigger

    def __repr__(self) -> str:
        return (
            f"<IrqIOAPIC id={self.id}, pin={self.pin}, vector={self.vector}, "
            f"trigger={self.trigger}|{self.polarity}>"
        )


class IrqMsi(IRQ):
    """
    An x86 Message Signaled Interrupt (MSI). Like conventional IRQs, these have a unique
    identifier, which here is the CPU vector the interrupt is delivered to. They also
    carry the interrupt’s source: which PCI device it comes from.

    Similarly to `Channel` IDs, manually assigned IDs may conflict with automatically assigned
    ones. In the future we may change automatic assignment to only happen after all manual
    assignment is complete.

    If using this class in a subsystem build hook, you should NEVER manually assign IDs.
    """

    def __init__(
        self,
        pci_bus: int,
        pci_device: int,
        pci_func: int,
        vector: int,
        handle: int,
        id: Optional[int] = None,
    ):
        require_non_negative(pci_bus, "PCI bus")
        require_non_negative(pci_device, "PCI device")
        require_non_negative(pci_func, "PCI function")
        require_non_negative(vector, "IRQ vector")
        require_non_negative(handle, "MSI handle")
        super().__init__(handle, id=id)
        self.pci_bus = pci_bus
        self.pci_device = pci_device
        self.pci_func = pci_func
        self.vector = vector

    @property
    def pci_dev_str(self) -> str:
        return f"{self.pci_bus}:{self.pci_device}.{self.pci_func}"

    # TODO: test this is correct
    def render(self, parent: et.Element):
        if self.id is None:
            raise RuntimeError("ID must be set before rendering an IRQ!")
        irq = et.SubElement(parent, "irq")
        irq.set("pcidev", self.pci_dev_str)
        irq.set("handle", str(self.irq))
        irq.set("vector", str(self.vector))
        irq.set("id", str(self.id))

    @property
    def number(self):
        raise RuntimeError("Number called on MSI IRQ - invalid!")

    @property
    def trigger(self):
        raise RuntimeError("Trigger called on MSI IRQ - invalid!")

    def __repr__(self) -> str:
        return (
            f"<IrqIOAPIC id={self.id}, {self.pci_dev_str}, vector={self.vector},"
            f"handle={self.irq}>"
        )

class ImsicIRQ(ConventionalIRQ):
    """
    An IMSIC minor identity in an interrupt file
    """
    def __init__(self, irq_num: int, id: Optional[int] = None):
        super().__init__(irq_num, IRQ.Trigger.EDGE, id=id)

    def render(self, parent: et.Element):
        et.SubElement(parent, "irq", irq=str(self.number), id=str(self.id))
