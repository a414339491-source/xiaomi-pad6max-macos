#!/usr/bin/env python3
"""Parse, inspect, and cleanly patch Apple Device Tree (ADT) binaries for yudi.

Unlike naive byte-level patching, this tool parses the full ADT node/property tree
and re-serializes it with strict 4-byte alignment so properties can be cleanly
removed or resized without corrupting the tree.
"""
from __future__ import annotations

import argparse
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Tuple

NOTCH_PROPERTIES = (
    "partially-occluded-display",
    "has-round-cornered-mac-display",
)

# SM8475 (yudi) low-bank (< 4 GiB) reserved ranges that XNU must NEVER adopt from
# /chosen/darwinboot-memory-outside, regardless of UEFI memory map flags:
#   - 0x80000000 + 0x0BC00000: HYP, DT, AOP, CMD_DB, SMEM, CPUCP, CDSP secure, Video, SLPI, CDSP, IPA, GPU zap, SPSS, SPU
#   - 0x9EE00000 + 0x1C200000: CVP, Camera, ADSP, Demura, DBI, UEFI FD/Stack/Heap, ramoops, ABL Kernel load, Display cont_splash
#   - 0xE0000000 + 0x00B00000: QHEE BSP, CPUSYS VM, HYP reserved
#   - 0xE5500000 + 0x00200000: TrustUI VM QRTR/vblk/swiotlb
#   - 0xE8800000 + 0x08C00000: TZ stats, tags, QTEE, TZApps
#   - 0xF8000000 + 0x08000000: Audio DSP fixed low DMA (0xF9000000/0xFB000000) + SM8475 0xF8000000 SError guard
SM8475_OUTSIDE_SLOTS = 64
SM8475_DRAM_BASE = 0x80000000
SM8475_DRAM_SIZE = 0x80000000
SM8475_DARWINBOOT_MEMORY_SIZE = 0x180000000
SM8475_OUTSIDE_KEPT: Tuple[Tuple[int, int], ...] = (
    (0x80000000, 0x0BC00000),
    (0x8BC00000, 0x13200000),  # stock.dtb mpss_region@8bc00000 (no-map XPU-protected)
    (0x9EE00000, 0x1C200000),
    (0xBB000000, 0x25000000),  # OEM VM + ABL initrd load band
    (0xE0000000, 0x00B00000),
    (0xE5500000, 0x00200000),
    (0xE8800000, 0x08C00000),
    (0xF8000000, 0x08000000),
)

MACOS27_TEXT_FIXUPS = (
    b"dyld_shared_cache_arm64e.03,5de1134,08060037,1f2003d5\x00"
    b"dyld_shared_cache_arm64e.03,5dfde50,c332082a,e303162a\x00"
    b"appstoreagent,6d3388,412a009021801f91,c12a009021803391\x00"
    b"dyld_shared_cache_arm64e.11,7389ac4,cbce2794,7bd32294\x00"
    # MenuBarAgent (macOS 27.3 26C5035r, from liuqin board.toml):
    # Enable Live Activities on non-notched displays while hiding BOTH black notch-pill layers when idle.
    b"MenuBarAgent,1fba74,48fd0736,1f2003d5\x00"
    b"MenuBarAgent,138008,5b079f1a,3b008052\x00"
    b"MenuBarAgent,1b3c50,e9179f1a,29008052\x00"
    b"MenuBarAgent,138388,3ccd1194,1f2003d5\x00"
    b"MenuBarAgent,1b8694,218300ad,cb024039\x00"
    b"MenuBarAgent,1b869c,a80314f8,6b010012\x00"
    b"MenuBarAgent,1b86a4,2203803d,2c008052\x00"
    b"MenuBarAgent,1b86e8,2800805248c51539,4cc515394bc91539\x00"
    # macOS 27.3 26C5035r loginwindow (LWRegisterForSleepWakeNotifications):
    # keep retrying WindowServer sleep-wake registration every 0.5 s instead of giving up after 10 s.
    b"loginwindow,7e53c,65050054,1f2003d5\x00"
    b"loginwindow,7e5f0,44b1ff54,8afdff17\x00"
    # macOS 27.3 26C5035r Network.framework (nw_http1_connection_send_final_chunk Sites A/B/C/D):
    # preserve/set final_chunk_pending (conn+804 |= 0x8000) when output_handler refuses 5-byte "0\r\n\r\n" frame under TX backpressure,
    # and prevent nw_protocol_http1_output_available early cbz bypass when output_queue is empty but final_chunk_pending is set.
    b"dyld_shared_cache_arm64e.01,30c2c50,e8fa4139,b9fcff17\x00"
    b"dyld_shared_cache_arm64e.01,30bb264,a8fa413988cb0737882435b008f944f9,a84a467908011132a84a06795afeff17\x00"
    b"dyld_shared_cache_arm64e.01,3120014,48fb4139484300376821359008f944f9,484b467908011132484b067918020014\x00"
    b"dyld_shared_cache_arm64e.01,30b7370,48c301b4a8fa4139f57b00f988000037,680000b5a84ac67908c3f936f57b00f9\x00"
    b"dyld_shared_cache_arm64e.01,30b7380,a82435d0,03000014\x00"
)


@dataclass
class AdtNode:
    properties: List[Tuple[str, int, bytes]] = field(default_factory=list)
    children: List["AdtNode"] = field(default_factory=list)

    @property
    def name(self) -> str:
        for k, _, v in self.properties:
            if k == "name":
                return v.split(b"\x00", 1)[0].decode("latin1")
        return ""

    def find(self, path: str) -> "AdtNode | None":
        parts = [p for p in path.strip("/").split("/") if p]
        cur = self
        for part in parts:
            nxt = next((c for c in cur.children if c.name == part), None)
            if nxt is None:
                return None
            cur = nxt
        return cur

    def delete_property(self, prop_name: str) -> bool:
        before = len(self.properties)
        self.properties = [p for p in self.properties if p[0] != prop_name]
        return len(self.properties) != before

    def set_property(self, prop_name: str, value: bytes, flags: int = 0) -> None:
        for idx, (k, fl, _) in enumerate(self.properties):
            if k == prop_name:
                self.properties[idx] = (k, fl, value)
                return
        self.properties.append((prop_name, flags, value))


def parse_adt(data: bytes) -> AdtNode:
    def read_node(offset: int) -> Tuple[AdtNode, int]:
        n_props, n_children = struct.unpack_from("<II", data, offset)
        offset += 8
        props: List[Tuple[str, int, bytes]] = []
        for _ in range(n_props):
            raw_name = data[offset : offset + 32]
            name = raw_name.split(b"\x00", 1)[0].decode("latin1")
            offset += 32
            raw_size = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            flags = raw_size & 0x80000000
            size = raw_size & 0x7FFFFFFF
            val = data[offset : offset + size]
            offset += (size + 3) & ~3
            props.append((name, flags, val))
        children: List[AdtNode] = []
        for _ in range(n_children):
            child, offset = read_node(offset)
            children.append(child)
        return AdtNode(props, children), offset

    root, end = read_node(0)
    if end != len(data):
        raise ValueError(f"ADT trailing bytes: parsed {end} of {len(data)}")
    return root


def serialize_adt(root: AdtNode) -> bytes:
    out = bytearray()

    def write_node(node: AdtNode) -> None:
        out.extend(struct.pack("<II", len(node.properties), len(node.children)))
        for name, flags, val in node.properties:
            raw_name = name.encode("latin1")
            if len(raw_name) >= 32:
                raise ValueError(f"ADT property name too long: {name!r}")
            out.extend(raw_name + b"\x00" * (32 - len(raw_name)))
            out.extend(struct.pack("<I", flags | len(val)))
            out.extend(val)
            pad = (-len(val)) & 3
            if pad:
                out.extend(b"\x00" * pad)
        for child in node.children:
            write_node(child)

    write_node(root)
    return bytes(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect and cleanly patch yudi ADT binaries.")
    ap.add_argument("input", type=Path, help="Input .adt file")
    ap.add_argument("-o", "--output", type=Path, default=None, help="Output .adt file")
    ap.add_argument(
        "--remove-notch",
        action="store_true",
        help="Delete partially-occluded-display and has-round-cornered-mac-display from /product",
    )
    ap.add_argument(
        "--no-camera-housing",
        action="store_true",
        help="Remove notch/round-corner keys AND set /product/artwork-device-subtype=0 (keeps Mac17,11 Wi-Fi/identity intact)",
    )
    ap.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override model/sub-product-type/fdr-product-type (e.g. Mac14,7 for non-notched MacBook Pro)",
    )
    ap.add_argument(
        "--soc-name",
        type=str,
        default=None,
        help="Set /product/product-soc-name (e.g. 'Snapdragon 8+ Gen 1') for About This Mac and machdep.cpu.brand_string",
    )
    ap.add_argument(
        "--fairplay-defaults",
        action="store_true",
        help="Ensure /defaults has insecure_hpr=1, fp-identity-scrambler-version=2, and no-effaceable-storage=1",
    )
    ap.add_argument(
        "--identity-nvram",
        action="store_true",
        help="Publish MLB/ROM in a CRC-checked NVV3 /chosen/nvram-proxy-data bank for akd/identityservicesd",
    )
    ap.add_argument(
        "--no-effaceable-storage",
        action="store_true",
        help="Set /defaults/no-effaceable-storage=1 so apfs.kext wraps container keybags without SEP (fixes Error 92 / SecureToken)",
    )
    ap.add_argument(
        "--maxvnodes",
        type=int,
        default=None,
        help="Set /defaults/kern.maxvnodes (e.g. 65536 to double hot VFS vnode cache for faster app launches)",
    )
    ap.add_argument(
        "--macos27-text-fixups",
        action="store_true",
        help="Install all 26C5035r signed-text fixups (QuartzCore BGRA/clone, appstoreagent Data catalog, Launchpad ATX, MenuBarAgent CenterHUD, and loginwindow sleep-wake retry)",
    )
    ap.add_argument(
        "--outside-memory",
        action="store_true",
        help="Populate /chosen/darwinboot-memory-outside and darwinboot-memory-outside-kept (ONLY for UEFI FDs that implement darwinboot-memory-outside-kept!)",
    )
    ap.add_argument(
        "--strip-outside-memory",
        action="store_true",
        help="Remove darwinboot-memory-outside* properties and restore proven high-bank dram-base=0x800000000, dram-size=0x280000000, darwinboot-memory-size=0x280000000",
    )
    ap.add_argument(
        "--verify-roundtrip",
        action="store_true",
        help="Verify lossless parse -> serialize byte identity before patching",
    )
    args = ap.parse_args()

    raw = args.input.read_bytes()
    root = parse_adt(raw)

    if args.verify_roundtrip:
        rebuilt = serialize_adt(root)
        if rebuilt != raw:
            raise SystemExit(f"FAIL: round-trip mismatch ({len(rebuilt)} vs {len(raw)} bytes)")
        print(f"OK: lossless round-trip verified ({len(raw)} bytes)")

    if args.remove_notch or args.no_camera_housing:
        product = root.find("/product")
        if product is None:
            raise SystemExit("ERROR: /product node not found in ADT")
        removed = [p for p in NOTCH_PROPERTIES if product.delete_property(p)]
        print(f"Removed from /product: {removed}")
        if args.no_camera_housing:
            product.set_property("artwork-device-subtype", struct.pack("<I", 0))
            print("Set /product/artwork-device-subtype -> 0")

    if args.model:
        raw_model = args.model.encode("ascii") + b"\x00"
        root.set_property("model", raw_model)
        product = root.find("/product")
        if product is not None:
            product.set_property("sub-product-type", raw_model)
            product.set_property("fdr-product-type", raw_model)
        print(f"Overrode model/sub-product-type/fdr-product-type -> {args.model}")

    if args.soc_name:
        product = root.find("/product")
        if product is None:
            raise SystemExit("ERROR: /product node not found in ADT")
        product.set_property("product-soc-name", args.soc_name.encode("ascii") + b"\x00")
        print(f"Set /product/product-soc-name -> {args.soc_name}")

    if args.fairplay_defaults:
        defaults = root.find("/defaults")
        if defaults is None:
            defaults = AdtNode(properties=[("name", 0, b"defaults\x00")])
            root.children.append(defaults)
        defaults.set_property("insecure_hpr", struct.pack("<I", 1))
        defaults.set_property("fp-identity-scrambler-version", struct.pack("<I", 2))
        defaults.set_property("no-effaceable-storage", struct.pack("<I", 1))
        print("Set /defaults/insecure_hpr=1, fp-identity-scrambler-version=2, no-effaceable-storage=1")

    if args.identity_nvram:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import yudi_identity
        mlb_prop = None
        for name, _flags, val in root.properties:
            if name == "mlb-serial-number":
                mlb_prop = val.split(b"\x00", 1)[0].decode("ascii", errors="strict")
        chosen = root.find("/chosen")
        mac = None
        chip_id = None
        if chosen is not None:
            for name, _flags, val in chosen.properties:
                if name == "mac-address-wifi0" and len(val) >= 6:
                    mac = val[:6]
                elif name == "unique-chip-id" and len(val) >= 8:
                    chip_id = val[:8]
        if mac is None:
            if chip_id is None:
                raise SystemExit("ERROR: --identity-nvram requires /chosen/mac-address-wifi0 or 8-byte /chosen/unique-chip-id")
            mac = yudi_identity.wifi_mac_from_chip_id(chip_id)
            chosen.set_property("mac-address-wifi0", mac)
        if not mlb_prop or len(mlb_prop) != 17:
            raise SystemExit("ERROR: --identity-nvram requires 17-char /mlb-serial-number")
        bank = yudi_identity.nvv3_build(mlb_prop, mac)
        chosen.set_property("nvram-proxy-data", bank)
        chosen.set_property("nvram-bank-size", struct.pack("<I", len(bank)))
        chosen.set_property("nvram-bank-count", struct.pack("<I", 1))
        chosen.set_property("nvram-current-bank", struct.pack("<I", 0))
        chosen.set_property("nvram-raw", struct.pack("<I", 0))
        opts = root.find("/options")
        if opts is None:
            opts = AdtNode(properties=[("name", 0, b"options\x00")])
            root.children.append(opts)
        opts.set_property("ROM", mac)
        opts.set_property("MLB", mlb_prop.encode("ascii"))
        print("Set /chosen 5-property NVV3 nvram-proxy-data and /options/{ROM,MLB}")

    if args.no_effaceable_storage:
        defaults = root.find("/defaults")
        if defaults is None:
            defaults = AdtNode(properties=[("name", 0, b"defaults\x00")])
            root.children.append(defaults)
        defaults.set_property("no-effaceable-storage", struct.pack("<I", 1))
        print("Set /defaults/no-effaceable-storage=1")

    if args.maxvnodes is not None:
        if args.maxvnodes < 16384 or args.maxvnodes > 262144:
            raise SystemExit(f"ERROR: --maxvnodes out of safe range [16384..262144]: {args.maxvnodes}")
        defaults = root.find("/defaults")
        if defaults is None:
            defaults = AdtNode(properties=[("name", 0, b"defaults\x00")])
            root.children.append(defaults)
        defaults.set_property("kern.maxvnodes", struct.pack("<I", args.maxvnodes))
        print(f"Set /defaults/kern.maxvnodes={args.maxvnodes}")

    if args.macos27_text_fixups:
        chosen = root.find("/chosen")
        if chosen is None:
            chosen = AdtNode(properties=[("name", 0, b"chosen\x00")])
            root.children.append(chosen)
        chosen.set_property("text-fixups", MACOS27_TEXT_FIXUPS)
        n_entries = len([x for x in MACOS27_TEXT_FIXUPS.split(b"\x00") if x])
        print(f"Set /chosen/text-fixups ({len(MACOS27_TEXT_FIXUPS)} bytes, {n_entries} entries)")

    if args.outside_memory and args.strip_outside_memory:
        raise SystemExit("ERROR: --outside-memory and --strip-outside-memory are mutually exclusive")

    if args.strip_outside_memory:
        chosen = root.find("/chosen")
        if chosen is None:
            chosen = AdtNode(properties=[("name", 0, b"chosen\x00")])
            root.children.append(chosen)
        chosen.delete_property("darwinboot-memory-outside")
        chosen.delete_property("darwinboot-memory-outside-kept")
        chosen.delete_property("darwinboot-memory-floor")
        chosen.set_property("dram-base", struct.pack("<Q", 0x800000000))
        chosen.set_property("dram-size", struct.pack("<Q", 0x280000000))
        chosen.set_property("darwinboot-memory-size", struct.pack("<Q", 0x280000000))
        print(
            "Stripped /chosen/darwinboot-memory-outside* and restored safe high-bank "
            "dram-base=0x800000000, dram-size=0x280000000, darwinboot-memory-size=0x280000000"
        )

    if args.outside_memory:
        chosen = root.find("/chosen")
        if chosen is None:
            chosen = AdtNode(properties=[("name", 0, b"chosen\x00")])
            root.children.append(chosen)
        chosen.set_property("dram-base", struct.pack("<Q", SM8475_DRAM_BASE))
        chosen.set_property("dram-size", struct.pack("<Q", SM8475_DRAM_SIZE))
        chosen.set_property("darwinboot-memory-size", struct.pack("<Q", SM8475_DARWINBOOT_MEMORY_SIZE))
        chosen.delete_property("darwinboot-memory-floor")
        chosen.set_property("darwinboot-memory-outside", bytes(SM8475_OUTSIDE_SLOTS * 16))
        kept_blob = b"".join(struct.pack("<QQ", base, size) for base, size in SM8475_OUTSIDE_KEPT)
        chosen.set_property("darwinboot-memory-outside-kept", kept_blob)
        print(
            f"Set /chosen dram-base={SM8475_DRAM_BASE:#x}, dram-size={SM8475_DRAM_SIZE:#x}, "
            f"darwinboot-memory-size={SM8475_DARWINBOOT_MEMORY_SIZE:#x} (8GB-safe floor, auto-expanded on 12/16GB), "
            f"darwinboot-memory-outside ({SM8475_OUTSIDE_SLOTS} slots) and "
            f"darwinboot-memory-outside-kept ({len(SM8475_OUTSIDE_KEPT)} bands)"
        )

    if args.output is not None:
        out_bytes = serialize_adt(root)
        parse_adt(out_bytes)  # Validate serialized output
        args.output.write_bytes(out_bytes)
        print(f"Wrote {args.output} ({len(out_bytes)} bytes, delta {len(out_bytes) - len(raw):+d} bytes)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
