# Copyright 2026, UNSW
# SPDX-License-Identifier: BSD-2-Clause

import os
import pathlib
import shutil
import subprocess

import pytest

from acacia import (
    ConfigStruct,
    ConfigStructResolver,
    ProtectionDomain,
    Subsystem,
    System,
)
from acacia.arch import aarch64

ELF_DIR = (
    pathlib.Path(__file__).resolve().parent.parent
    / "examples"
    / "dummy_configstruct_build"
)


class TestValidConfigStructTopLevel:
    """
    Make sure that the ConfigStruct class behaves as expected, before
    any resolution happens.
    """

    def test_empty_rejects_fields(self):
        with pytest.raises(ValueError, match="Empty config"):
            ConfigStruct({"foo": "bar"}, empty=True)

    bad_complex = ("🥹 oh no", "über", "🍝", "👩🏻‍⚖️", "⍗⌃")
    many_bad_utf16 = (chr(i) for i in range(256, 0x100000, 10))

    def test_nonascii_str_value_rejected_complex(self):
        for bad in self.bad_complex:
            with pytest.raises(ValueError, match="Config struct strings"):
                ConfigStruct({"An invalid value is": bad})

    def test_nonascii_str_key_rejected_complex(self):
        for bad in self.bad_complex:
            with pytest.raises(ValueError, match="Struct field names"):
                ConfigStruct({bad: "is an invalid key"})

    def test_nonascii_str_value_rejected_utf16(self):
        for bad in self.many_bad_utf16:
            with pytest.raises(ValueError, match="Config struct strings"):
                ConfigStruct({"An invalid value is": bad})

    def test_nonascii_str_key_rejected_utf16(self):
        for bad in self.many_bad_utf16:
            with pytest.raises(ValueError, match="Struct field names"):
                ConfigStruct({bad: "is an invalid key"})


class TestResolverPatchElfs:
    @pytest.fixture
    def build_dir(self, tmp_path, monkeypatch):
        for elf in ELF_DIR.glob("*.elf"):
            shutil.copy(elf, tmp_path)
        monkeypatch.chdir(tmp_path)
        return tmp_path

    @pytest.fixture
    def sdf(self):
        return System(aarch64, paddr_top=0x1_0000_0000)

    def driver_structs(self, pd, magic="i2c"):
        region = ConfigStruct(
            {"vaddr": 0x2000_0000, "size": 0x1000}, "region_resource_t"
        )
        virt = ConfigStruct(
            {"req_queue": region, "resp_queue": region, "num_buffers": 16, "id": 0},
            "i2c_connection_resource_t",
        )
        driver_config = ConfigStruct(
            {"magic": magic, "virt": virt},
            "i2c_driver_config_t",
            "i2c_driver_config",
            pd=pd,
        )
        device_resources = ConfigStruct(
            {
                "magic": magic,
                "num_regions": 0,
                "num_irqs": 0,
                "regions": [],
                "irqs": [],
            },
            "device_resources_t",
            "device_resources",
            pd=pd,
        )
        return [driver_config, device_resources]

    def resolve(self, build_dir, structs, patch_elfs=True, **kwargs):
        resolver = ConfigStructResolver(build_dir, **kwargs)
        resolver.add_structs(structs)
        resolver.resolve_and_create_all(patch_elfs=patch_elfs)

    def dump_section(self, build_dir, elf, section):
        out = build_dir / "section.bin"
        subprocess.run(
            ["llvm-objcopy", "--dump-section", f".{section}={out}", elf, os.devnull],
            check=True,
        )
        return out.read_bytes()

    def test_one_patched_copy_per_pd(self, build_dir, sdf):
        original = (build_dir / "i2c_driver.elf").read_bytes()
        pd = ProtectionDomain(sdf, "driver", "i2c_driver.elf", priority=1)

        self.resolve(build_dir, self.driver_structs(pd))

        assert pd.prog_image != "i2c_driver.elf"
        assert (
            len(list(build_dir.glob("*.elf"))) == len(list(ELF_DIR.glob("*.elf"))) + 1
        )
        assert (build_dir / "i2c_driver.elf").read_bytes() == original
        for section in ["i2c_driver_config", "device_resources"]:
            blob = build_dir / f"{pd.prog_image.removesuffix('.elf')}_{section}.data"
            assert self.dump_section(build_dir, pd.prog_image, section) == (
                blob.read_bytes()
            )

    def test_shared_elf_patched_separately(self, build_dir, sdf):
        original = (build_dir / "i2c_driver.elf").read_bytes()
        pd_a = ProtectionDomain(sdf, "driver_a", "i2c_driver.elf", priority=1)
        pd_b = ProtectionDomain(sdf, "driver_b", "i2c_driver.elf", priority=1)

        self.resolve(
            build_dir, self.driver_structs(pd_a, "a") + self.driver_structs(pd_b, "b")
        )

        assert pd_a.prog_image != pd_b.prog_image
        patched_a = (build_dir / pd_a.prog_image).read_bytes()
        patched_b = (build_dir / pd_b.prog_image).read_bytes()
        assert len({original, patched_a, patched_b}) == 3

    def test_copy_names_stable_between_runs(self, build_dir):
        # A rebuild should overwrite its own copies, not depend on creation order
        images = []
        for names in [["a", "b", "c"], ["c", "a", "b"]]:
            sdf = System(aarch64, paddr_top=0x1_0000_0000)
            pds = [
                ProtectionDomain(sdf, n, "i2c_driver.elf", priority=1) for n in names
            ]
            self.resolve(build_dir, [s for pd in pds for s in self.driver_structs(pd)])
            images.append({pd.name: pd.prog_image for pd in pds})

        assert images[0] == images[1]
        assert len(set(images[0].values())) == 3

    def test_copy_never_overwrites_original(self, build_dir, sdf):
        driver = ProtectionDomain(sdf, "driver", "i2c_driver.elf", priority=1)
        self.resolve(build_dir, self.driver_structs(driver))
        # Give another PD (without config) the copy's name as its own ELF
        taken = driver.prog_image
        contents = (build_dir / taken).read_bytes()

        sdf = System(aarch64, paddr_top=0x1_0000_0000)
        driver = ProtectionDomain(sdf, "driver", "i2c_driver.elf", priority=1)
        ProtectionDomain(sdf, "other", taken, priority=1)
        with pytest.raises(RuntimeError, match="would overwrite original ELF"):
            self.resolve(build_dir, self.driver_structs(driver))
        assert (build_dir / taken).read_bytes() == contents

    def test_no_patch_doesnt_patch(self, build_dir, sdf):
        original = (build_dir / "i2c_driver.elf").read_bytes()
        pd = ProtectionDomain(sdf, "driver", "i2c_driver.elf", priority=1)

        self.resolve(build_dir, self.driver_structs(pd), patch_elfs=False)

        assert pd.prog_image == "i2c_driver.elf"
        # Without patching, blobs are named after the original ELF
        assert (build_dir / "i2c_driver_i2c_driver_config.data").exists()
        assert (build_dir / "i2c_driver_device_resources.data").exists()
        assert len(list(build_dir.glob("i2c_driver*.elf"))) == 1
        assert (build_dir / "i2c_driver.elf").read_bytes() == original

    def test_missing_section(self, build_dir, sdf):
        pd = ProtectionDomain(sdf, "driver", "i2c_driver.elf", priority=1)
        struct = self.driver_structs(pd)[0]
        struct.section_name = "no_such_section"
        with pytest.raises(RuntimeError, match="Failed to patch"):
            self.resolve(build_dir, [struct])

    def test_same_section_twice(self, build_dir, sdf):
        pd = ProtectionDomain(sdf, "driver", "i2c_driver.elf", priority=1)
        with pytest.raises(RuntimeError, match="conflicting structs"):
            self.resolve(
                build_dir, self.driver_structs(pd, "a") + self.driver_structs(pd, "b")
            )

    def test_system_only_copies_pds_with_config(self, build_dir, sdf):
        driver = ProtectionDomain(sdf, "driver", "i2c_driver.elf", priority=2)
        client = ProtectionDomain(sdf, "client", "client1.elf", priority=1)
        structs = self.driver_structs(driver)

        class Driver(Subsystem):
            def generate_config_structs(self):
                return structs

        Driver(sdf, "i2c", clients_allowed=False)
        sdf._make_config_structs(build_dir)
        xml = sdf.render()

        assert driver.prog_image != "i2c_driver.elf"
        assert (build_dir / driver.prog_image).exists()
        assert client.prog_image == "client1.elf"
        images = {
            pd.get("name"): pd.find("program_image").get("path")
            for pd in xml.iter("protection_domain")
        }
        assert images == {"driver": driver.prog_image, "client": "client1.elf"}
