<!--
    Copyright 2026, UNSW

    SPDX-License-Identifier: BSD-2-Clause
-->


# Config structs

Config structs are a representation of a structure in a compiled program that we will pack with configuration data. Acacia will attempt to convert
Python values in the `ConfigStruct` to C values for all [supported types](#types).

Acacia will throw an error if any of the following conditions are true:
* Your config struct has fields that are not in the C code.
* Your config struct is missing fields that are not in the C code.
* Your config struct is empty, but isn't marked as `empty`.
* The Python type of a field is unsupported (e.g. `defaultdict`).
* The Python value of a field doesn't fit in the container, e.g. packing `-1` into an `unsigned` container or a `List[int]` has too many fields to fit into a C array.
* An integer value is too large for the bit width of the C type.


All `ConfigStruct`s must have:
* A `type_name` denoting the C type of this, e.g. `sddf_timer_client_config_t`.
* A list of `fields` - name-value pairs matching the layout of a struct. E.g.
  "queue_vaddr" : 0x20000000. Names must exactly match the name of the field in
  C and the value should be an appropriate Python type. All fields in the real
  struct should be present, otherwise an error will be thrown.

If a `ConfigStruct` is at the top level, i.e. it is corresponding to a symbol to patch
as opposed to being a `ConfigStruct` nested inside another `ConfigStruct`, it must define:
* `pd`: the `ProtectionDomain` the config corresponds to.
* `section_name`: The name of the ELF section this belongs to. This is used to objcopy the data blob if patching is requested.

In the event that a ConfigStruct is unused, or we want to zero-fill a struct inside of another
`ConfigStruct`, you may set the `empty` field to True. This will cause Acacia to skip trying
to populate it while suppressing the "missing field" error that would normally appear if you
ignore fields of a struct.

## Toolchain

In order to read the ELF files to find structs and later perform ELF section patching, Acacia needs
to use a system-provided `dwarfdump` and `objcopy` (by default, `llvm-dwarfdump` and `llvm-objcopy`).

If you use a different executable, you can pass in the name of the respective tools when creating your
`System`.

```python
system = System(aarch64, 0x100000, dtb, dwarfdump_name="your_dwarfdump", objcopy_name="your_objcopy")
```

## Generating and patching config structs

Acacia generates config struct data when running `write_xml_and_config`.

```python
system.write_xml_and_config(build_dir / "microkit_system.system", build_dir=build_dir, patch=True)
```

Upon running this, the `System` will find all ConfigStructs from all subsystems, create data blobs
for them, and perform a copy+patch if `patch=True`.

Patching will create new copies of each ELF file renamed as `<build_dir>/<original ELF name>_<pd.name>.elf`.
We create copies since multiple ProtectionDomains often share a single ELF file, so we must create
two instances to have two separate configurations. The data blob is then injected into the new ELF
with `objcopy` and the Acacia `ProtectionDomain` has its `prog_image` updated to point at the new
ELF. I.e. in the final XML, the `ProtectionDomain` now points at the copy, not the original file.

Without patching, no copying occurs and PDs keep pointing at the same ELF file, even if multiple
distinctly configured PDs use it.

Every run makes new copies, so old copies build up in `build_dir` until it is cleaned. Acacia will
simply overwrite the old file if there is a name collision (`id(pd)` is the same between runs).

### Config structs without Acacia patching

With `patch_elfs=False`, only the data blobs are outputted, named as  `<ELF name>_<section_name>.data`.

You can use these with an `objcopy` in your makefile as follows. This is not recommended, as Acacia
patching is much more flexible and saves a large amount of boilerplate.
```
$(OBJCOPY) --update-section .device_resources=i2c_driver_device_resources.data i2c_driver.elf
```

## Types

Acacia is able to serialise the following Python objects if they are a field:
* `int` - a number. Can be packed into a signed or unsigned container in C.
* `str` - a single character or string of characters.
* `bytes` or `bytearray` - an array of bytes.
* `ConfigStruct` - any other ConfigStruct. Can be `empty=True` if you want to mark a field as unused.
* Lists or tuples of any of the above (multidimensional currently unsupported).

NOTE: if packing into a `char` array, Acacia will enforce that the final byte is a null terminator.
