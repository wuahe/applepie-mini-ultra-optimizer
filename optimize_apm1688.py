#!/usr/bin/env python3
"""
ApplePie mini Ultra (APM1688 / Qualcomm SM6115 bengal) OTA Firmware Optimizer
-----------------------------------------------------------------------------
Self-contained, zero external Python dependencies (Python 3 + openssl CLI).
Performs safe same-length in-place ext4 config patching on vendor.img and
system.img without touching boot/dtbo/vbmeta or any binary, preserving 100%
of SELinux contexts and ext4 metadata.

Usage:
  1. Optimize official APM1688.zip:
       python3 optimize_apm1688.py APM1688.zip
     Outputs:
       - APM1688_optimized.zip   (copy to SD card root and rename to APM1688.zip)
       - applepie_update.json    (copy to SD card root alongside APM1688.zip)

  2. Verify an already-built optimized package:
       python3 optimize_apm1688.py --verify-only APM1688_optimized.zip applepie_update.json

Safety Guardrails (aborts automatically if any check fails):
  - Verifies 40-byte ApplePie prefix ("applepie" + 32 zero bytes)
  - Verifies AB OTA for pre-device=bengal
  - Verifies OTA certificate matches AOSP public testkey
  - Verifies top-level vbmeta has HASHTREE_DISABLED (flags & 0x1, dm-verity off)
  - Verifies all 2,500+ InstallOperation field-8 SHA-256 hashes, CrAU v2
    metadata & footer signatures, FILE_HASH, SignApk whole-file CMS signature,
    and applepie_update.json byte offsets.
"""

import argparse
import base64
import bz2
import hashlib
import json
import lzma
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

AOSP_TESTKEY_PUB_SHA256 = "9832a0dec6b5c3d5ae292803a2d5d5f77ec8e6741ef0cfd14c26c120a63c91c3"
AOSP_TESTKEY_PK8_URL = (
    "https://android.googlesource.com/platform/build/+/refs/heads/main/"
    "target/product/security/testkey.pk8?format=TEXT"
)
APPLEPIE_HDR40 = b"applepie" + b"\x00" * 32


# ============================================================================
# Minimal Protobuf Wire Codec
# ============================================================================
def enc_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def read_varint(buf: bytes, pos: int):
    res, shift = 0, 0
    while True:
        b = buf[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7


def parse_fields(buf: bytes):
    pos, fields = 0, []
    while pos < len(buf):
        tag, pos = read_varint(buf, pos)
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            v, pos = read_varint(buf, pos)
        elif wt == 2:
            l, pos = read_varint(buf, pos)
            v = buf[pos : pos + l]
            pos += l
        elif wt == 1:
            v = buf[pos : pos + 8]
            pos += 8
        elif wt == 5:
            v = buf[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wt}")
        fields.append((fn, wt, v))
    return fields


def encode_fields(fields) -> bytes:
    out = bytearray()
    for fn, wt, v in fields:
        out.extend(enc_varint((fn << 3) | wt))
        if wt == 0:
            out.extend(enc_varint(v))
        elif wt == 2:
            out.extend(enc_varint(len(v)))
            out.extend(v)
        elif wt in (1, 5):
            out.extend(v)
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wt}")
    return bytes(out)


# ============================================================================
# Minimal Read-Only / Same-Size In-Place Ext4 Handler
# ============================================================================
class Ext4Image:
    def __init__(self, path: str):
        self.path = path
        self.f = open(path, "rb")
        self.f.seek(1024)
        sb = self.f.read(1024)
        (
            self.inodes_count,
            self.blocks_count_lo,
            _, _, _, _,
            self.log_block_size,
            _,
            self.blocks_per_group,
            _,
            self.inodes_per_group,
        ) = struct.unpack("<11I", sb[0:44])
        magic = struct.unpack("<H", sb[56:58])[0]
        if magic != 0xEF53:
            raise RuntimeError(f"Not an ext4 image ({path}): magic={magic:#x}")
        self.block_size = 1024 << self.log_block_size
        self.inode_size = struct.unpack("<H", sb[88:90])[0]
        self.feature_incompat = struct.unpack("<I", sb[96:100])[0]
        self.desc_size = struct.unpack("<H", sb[254:256])[0] if (self.feature_incompat & 0x80) else 32
        if self.desc_size == 0:
            self.desc_size = 32
        self.gdt_offset = self.block_size if self.block_size > 1024 else 2048

    def close(self):
        self.f.close()

    def read_block(self, bno: int) -> bytes:
        self.f.seek(bno * self.block_size)
        return self.f.read(self.block_size)

    def get_inode(self, ino: int):
        grp = (ino - 1) // self.inodes_per_group
        idx = (ino - 1) % self.inodes_per_group
        self.f.seek(self.gdt_offset + grp * self.desc_size)
        gd = self.f.read(self.desc_size)
        it_lo = struct.unpack("<I", gd[8:12])[0]
        it_hi = struct.unpack("<I", gd[40:44])[0] if self.desc_size >= 64 else 0
        it = it_lo | (it_hi << 32)
        self.f.seek(it * self.block_size + idx * self.inode_size)
        raw = self.f.read(self.inode_size)
        mode, uid, size_lo = struct.unpack("<HHI", raw[0:8])
        flags = struct.unpack("<I", raw[32:36])[0]
        size_hi = struct.unpack("<I", raw[108:112])[0]
        size = size_lo | (size_hi << 32) if (mode & 0xF000) == 0x8000 else size_lo
        return {"ino": ino, "mode": mode, "size": size, "flags": flags, "block": raw[40:100]}

    def _read_extent_node(self, node_bytes: bytes, out_chunks: list):
        magic, entries, _, depth = struct.unpack("<HHHH", node_bytes[0:8])
        if magic != 0xF30A:
            raise RuntimeError(f"Bad ext4 extent magic: {magic:#x}")
        if depth == 0:
            for i in range(entries):
                off = 12 + i * 12
                ee_block, ee_len, start_hi, start_lo = struct.unpack("<IHHI", node_bytes[off : off + 12])
                uninit = ee_len > 32768
                if uninit:
                    ee_len -= 32768
                out_chunks.append((ee_block, ee_len, start_lo | (start_hi << 32), uninit))
        else:
            for i in range(entries):
                off = 12 + i * 12
                _, leaf_lo, leaf_hi, _ = struct.unpack("<IIHH", node_bytes[off : off + 12])
                self._read_extent_node(self.read_block(leaf_lo | (leaf_hi << 32)), out_chunks)

    def read_inode_data(self, inode) -> bytes:
        if (inode["mode"] & 0xF000) == 0xA000 and inode["size"] <= 60:
            return inode["block"][: inode["size"]]
        size = inode["size"]
        if inode["flags"] & 0x80000:
            chunks = []
            self._read_extent_node(inode["block"], chunks)
            buf = bytearray(size)
            for ee_block, ee_len, start, uninit in chunks:
                if uninit:
                    continue
                byte_off = ee_block * self.block_size
                if byte_off >= size:
                    continue
                to_read = min(ee_len * self.block_size, size - byte_off)
                self.f.seek(start * self.block_size)
                buf[byte_off : byte_off + to_read] = self.f.read(to_read)
            return bytes(buf)
        raise RuntimeError("Non-extent ext4 file not supported for in-place patching")

    def list_dir(self, ino: int):
        data = self.read_inode_data(self.get_inode(ino))
        pos, res = 0, []
        while pos + 8 <= len(data):
            e_ino, rec_len, name_len, ft = struct.unpack("<IHBB", data[pos : pos + 8])
            if rec_len == 0:
                break
            if e_ino != 0:
                res.append((data[pos + 8 : pos + 8 + name_len].decode("utf-8", "replace"), e_ino, ft))
            pos += rec_len
        return res

    def resolve(self, path: str):
        ino = 2
        for part in [p for p in path.split("/") if p]:
            found = None
            for name, e_ino, _ in self.list_dir(ino):
                if name == part:
                    found = e_ino
                    break
            if found is None:
                return None
            ino = found
        return ino


def patch_file_inplace(img_path: str, file_path: str, transform_fn) -> list:
    img = Ext4Image(img_path)
    ino = img.resolve(file_path)
    if ino is None:
        img.close()
        raise RuntimeError(f"File not found in ext4 image: {file_path}")
    inode = img.get_inode(ino)
    chunks = []
    img._read_extent_node(inode["block"], chunks)
    old_data = img.read_inode_data(inode)
    block_size = img.block_size
    img.close()

    new_data = transform_fn(old_data)
    if len(new_data) != len(old_data):
        raise RuntimeError(f"Same-length constraint violated for {file_path}: {len(old_data)} vs {len(new_data)}")
    if new_data == old_data:
        raise RuntimeError(f"No modifications applied to {file_path}")

    modified_blocks = set()
    size = inode["size"]
    with open(img_path, "r+b") as wf:
        for ee_block, ee_len, start, uninit in chunks:
            if uninit:
                raise RuntimeError(f"Uninitialized extent in {file_path}")
            byte_off = ee_block * block_size
            if byte_off >= size:
                continue
            to_write = min(ee_len * block_size, size - byte_off)
            wf.seek(start * block_size)
            wf.write(new_data[byte_off : byte_off + to_write])
            nblks = (to_write + block_size - 1) // block_size
            for b in range(start, start + nblks):
                modified_blocks.add(b)

    # Read-back check
    chk = Ext4Image(img_path)
    rb = chk.read_inode_data(chk.get_inode(chk.resolve(file_path)))
    chk.close()
    assert rb == new_data, f"Read-back verification failed for {file_path}"
    print(f"  [PATCH OK] {os.path.basename(img_path)}:{file_path} (blocks={sorted(modified_blocks)})")
    return sorted(modified_blocks)


# ============================================================================
# Target Configuration Patches (Edit here if customizing for other issues)
# ============================================================================
def patch_wcnss(data: bytes) -> bytes:
    text = data.decode("utf-8")
    repls = [
        ("gEnableImps=1", "gEnableImps=0"),
        ("gEnableBmps=1", "gEnableBmps=0"),
        ("McastBcastFilter=3", "McastBcastFilter=0"),
        ("gEnableDFSChnlScan=1", "gEnableDFSChnlScan=0"),
        ("gAllowDFSChannelRoam=1", "gAllowDFSChannelRoam=0"),
        ("gEnablePowerSaveOffload=2", "gEnablePowerSaveOffload=0"),
        ("gEnablefwlog=1", "gEnablefwlog=0"),
        ("gEnableMemDeepSleep=1", "gEnableMemDeepSleep=0"),
        ("gEnableMacAddrSpoof=1", "gEnableMacAddrSpoof=0"),
        ("gEnableNUDTracking=1", "gEnableNUDTracking=0"),
    ]
    for old, new in repls:
        assert old in text, f"Expected '{old}' in WCNSS_qcom_cfg.ini"
        assert len(old) == len(new)
        text = text.replace(old, new, 1)
    return text.encode("utf-8")


def patch_supplicant_rc(data: bytes) -> bytes:
    text = data.decode("utf-8")
    old = "-O/data/vendor/wifi/wpa/sockets -dd \\"
    new = "-O/data/vendor/wifi/wpa/sockets     \\"
    assert old in text, "Expected '-dd' in android.hardware.wifi.supplicant-service.rc"
    assert len(old) == len(new)
    return text.replace(old, new, 1).encode("utf-8")


def patch_vendor_prop(data: bytes) -> bytes:
    text = data.decode("utf-8")
    for old, new in [
        ("dalvik.vm.heapsize=256m", "dalvik.vm.heapsize=512m"),
        ("dalvik.vm.heapgrowthlimit=128m", "dalvik.vm.heapgrowthlimit=256m"),
    ]:
        assert old in text, f"Expected '{old}' in vendor/build.prop"
        assert len(old) == len(new)
        text = text.replace(old, new, 1)
    comment = "# autogenerated by build/make/tools/buildinfo_common.sh"
    assert comment in text, "Expected comment placeholder in vendor/build.prop"
    ssr = "persist.vendor.ssr.restart_level=ALL_ENABLE"
    pad = len(comment) - len(ssr) - 1
    assert pad >= 1
    repl = ssr + "\n" + ("#" + " " * (pad - 1))
    assert len(repl) == len(comment)
    text = text.replace(comment, repl, 1)
    return text.encode("utf-8")


def patch_system_prop(data: bytes) -> bytes:
    text = data.decode("utf-8")
    for old, new in [
        ("persist.vendor.cne.feature=1", "persist.vendor.cne.feature=0"),
        ("persist.traced.enable=1", "persist.traced.enable=0"),
    ]:
        assert old in text, f"Expected '{old}' in system/build.prop"
        assert len(old) == len(new)
        text = text.replace(old, new, 1)
    return text.encode("utf-8")


# ============================================================================
# Crypto & Verification Helpers
# ============================================================================
def file_sha256(path: str) -> bytes:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.digest()


def extract_raw_sig_from_pb(pb: bytes) -> bytes:
    outer = parse_fields(pb)
    inner = parse_fields(outer[0][2])
    for fn, wt, v in inner:
        if fn == 2 and wt == 2:
            return v
    raise RuntimeError("No RSA signature found in Signatures protobuf")


def ensure_testkey_pem(key_arg: str, work_dir: str) -> str:
    if key_arg and os.path.exists(key_arg):
        pem_path = key_arg
    else:
        pem_path = os.path.join(work_dir, "testkey.pem")
        pk8_path = os.path.join(work_dir, "testkey.pk8")
        print(f"Downloading AOSP public testkey.pk8 from {AOSP_TESTKEY_PK8_URL} ...")
        b64 = urllib.request.urlopen(AOSP_TESTKEY_PK8_URL, timeout=20).read()
        with open(pk8_path, "wb") as f:
            f.write(base64.b64decode(b64))
        subprocess.check_call(["openssl", "pkcs8", "-inform", "DER", "-nocrypt", "-in", pk8_path, "-out", pem_path])

    pub = subprocess.check_output(["openssl", "rsa", "-in", pem_path, "-pubout"], stderr=subprocess.DEVNULL)
    pub_hash = hashlib.sha256(pub).hexdigest()
    if pub_hash != AOSP_TESTKEY_PUB_SHA256:
        raise RuntimeError(f"Private key pubkey SHA-256 mismatch! Got {pub_hash}, expected {AOSP_TESTKEY_PUB_SHA256}")
    return pem_path


def verify_package(zip_path: str, json_path: str):
    print(f"\n=== Verifying {zip_path} + {json_path} ===")
    with open(zip_path, "rb") as f:
        hdr40 = f.read(40)
        pk = f.read(4)
    assert hdr40 == APPLEPIE_HDR40, "Missing 40-byte ApplePie header!"
    assert pk == b"PK\x03\x04", "Byte 40 is not ZIP magic PK\\x03\\x04!"

    with zipfile.ZipFile(zip_path) as zf:
        otacert = zf.read("META-INF/com/android/otacert")
        meta = zf.read("META-INF/com/android/metadata").decode()
        props = dict(l.split("=", 1) for l in zf.read("payload_properties.txt").decode().splitlines() if "=" in l)

    with tempfile.NamedTemporaryFile(delete=False) as fc:
        fc.write(otacert)
        cert_path = fc.name
    pub = subprocess.check_output(["openssl", "x509", "-in", cert_path, "-pubkey", "-noout"])
    os.unlink(cert_path)
    assert hashlib.sha256(pub).hexdigest() == AOSP_TESTKEY_PUB_SHA256, "otacert is not AOSP testkey!"

    with tempfile.NamedTemporaryFile(delete=False) as fp:
        fp.write(pub)
        pub_path = fp.name

    def verify_rsa(digest: bytes, sig: bytes, alg: str):
        with tempfile.NamedTemporaryFile(delete=False) as fd, tempfile.NamedTemporaryFile(delete=False) as fs:
            fd.write(digest)
            dn = fd.name
            fs.write(sig)
            sn = fs.name
        try:
            r = subprocess.run(
                ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", pub_path, "-in", dn, "-sigfile", sn, "-pkeyopt", f"digest:{alg}"],
                capture_output=True, text=True,
            )
            assert r.returncode == 0, f"RSA-{alg} verify failed: {r.stdout} {r.stderr}"
        finally:
            os.unlink(dn)
            os.unlink(sn)

    try:
        # 1. SignApk whole-file PKCS#7 SHA1withRSA (over bytes [40 .. total - clen - 2])
        total = os.path.getsize(zip_path)
        with open(zip_path, "rb") as f:
            f.seek(-6, 2)
            sig_start, magic, clen = struct.unpack("<HHH", f.read(6))
            assert magic == 0xFFFF, f"Invalid SignApk magic {magic:#x}"
            f.seek(total - clen - 2)
            assert struct.unpack("<H", f.read(2))[0] == clen, "EOCD comment_len mismatch"
            f.seek(total - sig_start)
            sig_der = f.read(sig_start - 6)
        idx = sig_der.rfind(b"\x04\x82\x01\x00")
        assert idx != -1, "Could not find RSA-2048 sig in CMS DER"
        cms_sig = sig_der[idx + 4 : idx + 4 + 256]
        h_sha1 = hashlib.sha1()
        with open(zip_path, "rb") as f:
            f.seek(40)
            rem = total - 40 - clen - 2
            while rem > 0:
                b = f.read(min(rem, 4 * 1024 * 1024))
                h_sha1.update(b)
                rem -= len(b)
        verify_rsa(h_sha1.digest(), cms_sig, "sha1")
        print("  [PASS 1/5] 40-byte ApplePie header + SignApk whole-file CMS signature OK")

        # 2. Check applepie_update.json vs metadata ota-property-files
        p_line = [l for l in meta.splitlines() if l.startswith("ota-property-files=")][0].split("=", 1)[1].strip()
        entries = dict((p.split(":")[0], (int(p.split(":")[1]), int(p.split(":")[2]))) for p in p_line.split(","))
        cfg = json.load(open(json_path, encoding="utf-8"))
        for pf in cfg["ab_config"]["property_files"]:
            exp_off, exp_sz = entries[pf["filename"]]
            assert pf["offset"] == exp_off and pf["size"] == exp_sz, f"JSON mismatch for {pf['filename']}"
        print("  [PASS 2/5] applepie_update.json & ota-property-files offsets exact match")

        # 3 & 4. Check CrAU v2 metadata_signature, ALL field-8 op hashes, footer signature (WITHOUT metadata_signature), FILE_HASH
        p_off, p_sz = entries["payload.bin"]
        with open(zip_path, "rb") as f:
            f.seek(40 + p_off)
            hdr = f.read(24)
            assert hdr[:4] == b"CrAU"
            _, mlen, slen = struct.unpack(">QQI", hdr[4:])
            manifest = f.read(mlen)
            meta_sig = f.read(slen)
            assert 24 + mlen == int(props["METADATA_SIZE"])
            assert base64.b64encode(hashlib.sha256(hdr + manifest).digest()).decode() == props["METADATA_HASH"]
            verify_rsa(hashlib.sha256(hdr + manifest).digest(), extract_raw_sig_from_pb(meta_sig), "sha256")
            print("  [PASS 3/5] payload.bin metadata_signature & METADATA_HASH/SIZE OK")

            data_start = 40 + p_off + 24 + mlen + slen
            checked = 0
            for fn, wt, v in parse_fields(manifest):
                if fn == 13 and wt == 2:
                    for pfn, pwt, pv in parse_fields(v):
                        if pfn == 8 and pwt == 2:
                            of = dict((k, val) for k, _, val in parse_fields(pv))
                            if 2 not in of or of.get(3, 0) == 0:
                                continue
                            assert 8 in of and len(of[8]) == 32
                            f.seek(data_start + of[2])
                            assert hashlib.sha256(f.read(of[3])).digest() == of[8]
                            checked += 1
            print(f"  [PASS 4/5] All {checked} InstallOperation field-8 SHA-256 hashes OK")

            f.seek(data_start)
            h_footer = hashlib.sha256(hdr + manifest)  # CrAU v2: excludes metadata_signature!
            h_file = hashlib.sha256(hdr + manifest + meta_sig)
            rem = p_sz - 24 - mlen - slen - slen
            while rem > 0:
                b = f.read(min(rem, 4 * 1024 * 1024))
                h_footer.update(b)
                h_file.update(b)
                rem -= len(b)
            footer_sig = f.read(slen)
            h_file.update(footer_sig)
            verify_rsa(h_footer.digest(), extract_raw_sig_from_pb(footer_sig), "sha256")
            assert p_sz == int(props["FILE_SIZE"])
            assert base64.b64encode(h_file.digest()).decode() == props["FILE_HASH"]
            print("  [PASS 5/5] payload.bin CrAU v2 footer signature & FILE_HASH/FILE_SIZE OK")
    finally:
        os.unlink(pub_path)
    print("=== ALL 5 CHECKS PASSED! Ready to flash. ===")


# ============================================================================
# Main Optimization Pipeline
# ============================================================================
def extract_partitions(orig_zip: str, payload_abs_start: int, manifest: bytes, data_abs_start: int, out_dir: str, targets: set):
    block_size = 4096
    for fn, wt, v in parse_fields(manifest):
        if fn == 3 and wt == 0:
            block_size = v
    with open(orig_zip, "rb") as raw:
        for fn, wt, v in parse_fields(manifest):
            if fn != 13 or wt != 2:
                continue
            pname, ops, new_size = "", [], 0
            for pfn, pwt, pv in parse_fields(v):
                if pfn == 1:
                    pname = pv.decode()
                elif pfn == 7:
                    for ifn, _, iv in parse_fields(pv):
                        if ifn == 1:
                            new_size = iv
                elif pfn == 8:
                    ops.append(pv)
            if pname not in targets:
                continue
            out_path = os.path.join(out_dir, f"{pname}.img")
            print(f"  Extracting {pname}.img ({new_size / 1024 / 1024:.2f} MB) ...")
            with open(out_path, "wb") as out:
                out.truncate(new_size)
                for op in ops:
                    otype = doff = dlen = 0
                    dst_extents = []
                    for k, _, val in parse_fields(op):
                        if k == 1: otype = val
                        elif k == 2: doff = val
                        elif k == 3: dlen = val
                        elif k == 6:
                            sb = nb = 0
                            for ek, _, ev in parse_fields(val):
                                if ek == 1: sb = ev
                                elif ek == 2: nb = ev
                            dst_extents.append((sb, nb))
                    if otype == 6:
                        continue
                    raw.seek(data_abs_start + doff)
                    chunk = raw.read(dlen)
                    if otype == 0: data = chunk
                    elif otype == 1: data = bz2.decompress(chunk)
                    elif otype == 8: data = lzma.decompress(chunk)
                    else: raise RuntimeError(f"Unsupported op type {otype}")
                    pos = 0
                    for sb, nb in dst_extents:
                        out.seek(sb * block_size)
                        sz = nb * block_size
                        out.write(data[pos : pos + sz])
                        pos += sz


def optimize(orig_zip: str, out_zip: str, out_json: str, key_arg: str):
    print(f"=== Step 1: Safety Pre-flight Checks on {orig_zip} ===")
    with open(orig_zip, "rb") as f:
        hdr40 = f.read(40)
        pk = f.read(4)
    if hdr40 != APPLEPIE_HDR40 or pk != b"PK\x03\x04":
        raise RuntimeError("ABORT: Input file does not have the 40-byte ApplePie header ('applepie' + 32 zeros)!")

    with zipfile.ZipFile(orig_zip) as zf:
        orig_meta_txt = zf.read("META-INF/com/android/metadata").decode()
        orig_meta_pb = zf.read("META-INF/com/android/metadata.pb")
        orig_apex_pb = zf.read("apex_info.pb")
        orig_care_pb = zf.read("care_map.pb")
        orig_otacert = zf.read("META-INF/com/android/otacert")
        pinfo = zf.getinfo("payload.bin")

    if "ota-type=AB" not in orig_meta_txt or "pre-device=bengal" not in orig_meta_txt:
        raise RuntimeError("ABORT: Firmware is not AB OTA for pre-device=bengal (APM1688)!")

    work_dir = tempfile.mkdtemp(prefix="apm1688_opt_")
    try:
        cert_pem = os.path.join(work_dir, "otacert.pem")
        with open(cert_pem, "wb") as f:
            f.write(orig_otacert)
        pub = subprocess.check_output(["openssl", "x509", "-in", cert_pem, "-pubkey", "-noout"])
        if hashlib.sha256(pub).hexdigest() != AOSP_TESTKEY_PUB_SHA256:
            raise RuntimeError("ABORT: Firmware is NOT signed with AOSP public testkey! Cannot safely re-sign.")
        print("  [OK] Confirmed APM1688 (bengal AB OTA) + 40-byte header + AOSP public testkey")

        key_pem = ensure_testkey_pem(key_arg, work_dir)

        with open(orig_zip, "rb") as raw:
            raw.seek(pinfo.header_offset)
            lh = raw.read(30)
            nlen, elen = struct.unpack("<HH", lh[26:30])
            orig_payload_start = pinfo.header_offset + 30 + nlen + elen
            raw.seek(orig_payload_start)
            orig_hdr = raw.read(24)
            assert orig_hdr[:4] == b"CrAU"
            version, orig_manifest_len, orig_sig_len = struct.unpack(">QQI", orig_hdr[4:])
            orig_manifest = raw.read(orig_manifest_len)
            orig_meta_sig = raw.read(orig_sig_len)
            orig_data_start = orig_payload_start + 24 + orig_manifest_len + orig_sig_len

        print("\n=== Step 2: Extracting vbmeta, vendor, system & checking AVB flags ===")
        extract_partitions(orig_zip, orig_payload_start, orig_manifest, orig_data_start, work_dir, {"vbmeta", "vendor", "system"})

        with open(os.path.join(work_dir, "vbmeta.img"), "rb") as vf:
            vb = vf.read(124)
        vals = struct.unpack(">4sIIQQIQQQQQQQQQQQI", vb)
        if vals[0] != b"AVB0" or (vals[17] & 0x1) == 0:
            raise RuntimeError(f"ABORT: vbmeta does NOT have HASHTREE_DISABLED (flags={vals[17]:#x})! Unsafe to patch ext4.")
        print(f"  [OK] Confirmed vbmeta flags={vals[17]:#x} (HASHTREE_DISABLED / dm-verity off)")

        print("\n=== Step 3: Same-length in-place patching of vendor.img & system.img ===")
        v_img = os.path.join(work_dir, "vendor.img")
        s_img = os.path.join(work_dir, "system.img")
        v_blks = set()
        v_blks.update(patch_file_inplace(v_img, "/etc/wifi/WCNSS_qcom_cfg.ini", patch_wcnss))
        v_blks.update(patch_file_inplace(v_img, "/etc/init/android.hardware.wifi.supplicant-service.rc", patch_supplicant_rc))
        v_blks.update(patch_file_inplace(v_img, "/build.prop", patch_vendor_prop))
        s_blks = set(patch_file_inplace(s_img, "/system/build.prop", patch_system_prop))

        print("\n=== Step 4: Rebuilding payload.bin & signing with AOSP testkey ===")
        patched_imgs = {"vendor": (v_img, v_blks), "system": (s_img, s_blks)}
        new_part_hashes = {"vendor": file_sha256(v_img), "system": file_sha256(s_img)}

        mfields = parse_fields(orig_manifest)
        block_size = 4096
        for fn, wt, v in mfields:
            if fn == 3 and wt == 0:
                block_size = v

        inner_sig_fields = parse_fields(parse_fields(orig_meta_sig)[0][2])

        def sign_pb(digest_bytes: bytes) -> bytes:
            with tempfile.NamedTemporaryFile(delete=False) as fd:
                fd.write(digest_bytes)
                dn = fd.name
            try:
                sig = subprocess.check_output(
                    ["openssl", "pkeyutl", "-sign", "-inkey", key_pem, "-in", dn, "-pkeyopt", "digest:sha256"]
                )
            finally:
                os.unlink(dn)
            inner = [(2, 2, sig) if f == 2 else (f, w, val) for f, w, val in inner_sig_fields]
            pb = encode_fields([(1, 2, encode_fields(inner))])
            assert len(pb) == orig_sig_len
            return pb

        op_plan = []
        cur_data_off = 0
        new_mfields = []
        recomp = 0

        for fn, wt, v in mfields:
            if fn == 13 and wt == 2:
                pfields = parse_fields(v)
                pname = next((pv.decode() for pfn, _, pv in pfields if pfn == 1), "")
                mod_blocks = patched_imgs[pname][1] if pname in patched_imgs else set()
                img_f = open(patched_imgs[pname][0], "rb") if pname in patched_imgs else None
                new_pfields = []
                for pfn, pwt, pv in pfields:
                    if pfn == 7 and pwt == 2 and pname in new_part_hashes:
                        new_if = [(2, 2, new_part_hashes[pname]) if ifn == 2 else (ifn, iwt, iv) for ifn, iwt, iv in parse_fields(pv)]
                        new_pfields.append((7, 2, encode_fields(new_if)))
                    elif pfn == 8 and pwt == 2:
                        ofields = parse_fields(pv)
                        doff = dlen = 0
                        has_data = False
                        dst_extents = []
                        for ofn, _, ov in ofields:
                            if ofn == 2: doff = ov; has_data = True
                            elif ofn == 3: dlen = ov
                            elif ofn == 6:
                                sb = nb = 0
                                for efn, _, ev in parse_fields(ov):
                                    if efn == 1: sb = ev
                                    elif efn == 2: nb = ev
                                dst_extents.append((sb, nb))
                        if not has_data or dlen == 0:
                            new_pfields.append((8, 2, pv))
                            continue
                        touched = any(sb <= b < sb + nb for sb, nb in dst_extents for b in mod_blocks) if mod_blocks else False
                        if touched:
                            raw_buf = bytearray()
                            for sb, nb in dst_extents:
                                img_f.seek(sb * block_size)
                                raw_buf.extend(img_f.read(nb * block_size))
                            comp = lzma.compress(bytes(raw_buf), format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC32, preset=6)
                            new_dhash = hashlib.sha256(comp).digest()
                            new_of = []
                            seen = set()
                            for ofn, owt, ov in ofields:
                                if ofn == 1: new_of.append((1, 0, 8)); seen.add(1)
                                elif ofn == 2: new_of.append((2, 0, cur_data_off)); seen.add(2)
                                elif ofn == 3: new_of.append((3, 0, len(comp))); seen.add(3)
                                elif ofn == 8: new_of.append((8, 2, new_dhash)); seen.add(8)
                                else: new_of.append((ofn, owt, ov))
                            if 1 not in seen: new_of.insert(0, (1, 0, 8))
                            if 2 not in seen: new_of.append((2, 0, cur_data_off))
                            if 3 not in seen: new_of.append((3, 0, len(comp)))
                            if 8 not in seen: new_of.append((8, 2, new_dhash))
                            op_plan.append(("bytes", comp))
                            cur_data_off += len(comp)
                            recomp += 1
                            new_pfields.append((8, 2, encode_fields(new_of)))
                        else:
                            new_of = [(2, 0, cur_data_off) if ofn == 2 else (ofn, owt, ov) for ofn, owt, ov in ofields]
                            op_plan.append(("copy", orig_data_start + doff, dlen))
                            cur_data_off += dlen
                            new_pfields.append((8, 2, encode_fields(new_of)))
                    else:
                        new_pfields.append((pfn, pwt, pv))
                if img_f:
                    img_f.close()
                new_mfields.append((13, 2, encode_fields(new_pfields)))
            elif fn == 4 and wt == 0:
                new_mfields.append((4, 0, -1))
            else:
                new_mfields.append((fn, wt, v))

        final_mfields = [(4, 0, cur_data_off) if (fn == 4 and wt == 0) else (fn, wt, v) for fn, wt, v in new_mfields]
        new_manifest = encode_fields(final_mfields)
        new_hdr = b"CrAU" + struct.pack(">QQI", version, len(new_manifest), orig_sig_len)
        meta_digest = hashlib.sha256(new_hdr + new_manifest).digest()
        new_meta_sig = sign_pb(meta_digest)

        out_payload = os.path.join(work_dir, "payload.bin")
        print(f"  Writing payload.bin ({recomp} ops recompressed) ...")
        h_footer = hashlib.sha256(new_hdr + new_manifest)  # CrAU v2 excludes metadata_signature
        h_file = hashlib.sha256(new_hdr + new_manifest + new_meta_sig)
        with open(orig_zip, "rb") as raw, open(out_payload, "wb") as pf:
            pf.write(new_hdr)
            pf.write(new_manifest)
            pf.write(new_meta_sig)
            for item in op_plan:
                if item[0] == "bytes":
                    b = item[1]
                    pf.write(b); h_footer.update(b); h_file.update(b)
                else:
                    _, abs_off, length = item
                    raw.seek(abs_off)
                    rem = length
                    while rem > 0:
                        b = raw.read(min(rem, 4 * 1024 * 1024))
                        pf.write(b); h_footer.update(b); h_file.update(b)
                        rem -= len(b)
            footer_sig = sign_pb(h_footer.digest())
            pf.write(footer_sig)
            h_file.update(footer_sig)

        new_payload_size = os.path.getsize(out_payload)
        new_meta_size = len(new_hdr) + len(new_manifest)
        new_props = (
            f"FILE_HASH={base64.b64encode(h_file.digest()).decode()}\n"
            f"FILE_SIZE={new_payload_size}\n"
            f"METADATA_HASH={base64.b64encode(meta_digest).decode()}\n"
            f"METADATA_SIZE={new_meta_size}\n"
        ).encode("utf-8")

        print("\n=== Step 5: Packing SignApk OTA ZIP + 40-byte ApplePie header + JSON ===")
        def build_meta(prop_s, stream_s):
            lines = []
            for l in orig_meta_txt.splitlines():
                if l.startswith("ota-property-files="): lines.append(f"ota-property-files={prop_s}")
                elif l.startswith("ota-streaming-property-files="): lines.append(f"ota-streaming-property-files={stream_s}")
                else: lines.append(l)
            txt = ("\n".join(lines) + "\n").encode("utf-8")
            new_pb = []
            for fn, wt, v in parse_fields(orig_meta_pb):
                if fn == 8 and wt == 2:
                    kv = dict((k, val) for k, _, val in parse_fields(v))
                    k = kv.get(1, b"").decode()
                    if k == "ota-property-files":
                        v = encode_fields([(1, 2, b"ota-property-files"), (2, 2, prop_s.encode())])
                    elif k == "ota-streaming-property-files":
                        v = encode_fields([(1, 2, b"ota-streaming-property-files"), (2, 2, stream_s.encode())])
                new_pb.append((fn, wt, v))
            return txt, encode_fields(new_pb)

        prop_pad, stream_pad = 220, 140
        m_txt, m_pb = build_meta(" " * prop_pad, " " * stream_pad)
        for _ in range(3):
            off = 0
            offs = {}
            for name, sz in [
                ("META-INF/com/android/metadata", len(m_txt)),
                ("META-INF/com/android/metadata.pb", len(m_pb)),
                ("apex_info.pb", len(orig_apex_pb)),
                ("care_map.pb", len(orig_care_pb)),
                ("payload.bin", new_payload_size),
                ("payload_properties.txt", len(new_props)),
            ]:
                do = off + 30 + len(name)
                offs[name] = (do, sz)
                off = do + sz
            pm_sz = new_meta_size + orig_sig_len
            p_off, p_sz = offs["payload.bin"]
            pp_off, pp_sz = offs["payload_properties.txt"]
            ax_off, ax_sz = offs["apex_info.pb"]
            cm_off, cm_sz = offs["care_map.pb"]
            mt_off, mt_sz = offs["META-INF/com/android/metadata"]
            mp_off, mp_sz = offs["META-INF/com/android/metadata.pb"]
            prop_s = f"payload_metadata.bin:{p_off}:{pm_sz},payload.bin:{p_off}:{p_sz},payload_properties.txt:{pp_off}:{pp_sz},apex_info.pb:{ax_off}:{ax_sz},care_map.pb:{cm_off}:{cm_sz},metadata:{mt_off}:{mt_sz},metadata.pb:{mp_off}:{mp_sz}".ljust(prop_pad)
            stream_s = f"payload.bin:{p_off}:{p_sz},payload_properties.txt:{pp_off}:{pp_sz},apex_info.pb:{ax_off}:{ax_sz},care_map.pb:{cm_off}:{cm_sz},metadata:{mt_off}:{mt_sz},metadata.pb:{mp_off}:{mp_sz}".ljust(stream_pad)
            m_txt, m_pb = build_meta(prop_s, stream_s)

        raw_zip = os.path.join(work_dir, "unsigned.zip")
        zipfile.ZIP64_LIMIT = (1 << 32) - 1
        dt = (2009, 1, 1, 0, 0, 0)
        with zipfile.ZipFile(raw_zip, "w", allowZip64=False) as zout:
            for name, data, comp in [
                ("META-INF/com/android/metadata", m_txt, zipfile.ZIP_STORED),
                ("META-INF/com/android/metadata.pb", m_pb, zipfile.ZIP_STORED),
                ("apex_info.pb", orig_apex_pb, zipfile.ZIP_STORED),
                ("care_map.pb", orig_care_pb, zipfile.ZIP_STORED),
            ]:
                zi = zipfile.ZipInfo(name, dt); zi.compress_type = comp
                zout.writestr(zi, data)
            zout.write(out_payload, "payload.bin", compress_type=zipfile.ZIP_STORED)
            zi_pp = zipfile.ZipInfo("payload_properties.txt", dt); zi_pp.compress_type = zipfile.ZIP_STORED
            zout.writestr(zi_pp, new_props)
            zi_oc = zipfile.ZipInfo("META-INF/com/android/otacert", dt); zi_oc.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(zi_oc, orig_otacert)

        # SignApk Whole-file PKCS#7 SHA1withRSA
        zsz = os.path.getsize(raw_zip)
        sig_der_path = os.path.join(work_dir, "ota_sig.der")
        proc = subprocess.Popen(
            ["openssl", "cms", "-sign", "-binary", "-md", "sha1", "-noattr", "-outform", "DER", "-signer", cert_pem, "-inkey", key_pem, "-out", sig_der_path],
            stdin=subprocess.PIPE,
        )
        with open(raw_zip, "rb") as rf:
            rem = zsz - 2
            while rem > 0:
                b = rf.read(min(rem, 4 * 1024 * 1024))
                proc.stdin.write(b)
                rem -= len(b)
        proc.stdin.close()
        assert proc.wait() == 0, "openssl cms -sign failed"
        sig_der = open(sig_der_path, "rb").read()
        prefix = b"signed by SignApk\x00"
        clen = len(prefix) + len(sig_der) + 6
        comment = prefix + sig_der + struct.pack("<HHH", len(sig_der) + 6, 0xFFFF, clen)
        with open(raw_zip, "r+b") as wf:
            wf.seek(zsz - 2)
            wf.write(struct.pack("<H", clen))
            wf.write(comment)

        # Prepend 40-byte ApplePie header to final output ZIP
        with open(raw_zip, "rb") as fin, open(out_zip, "wb") as fout:
            fout.write(APPLEPIE_HDR40)
            shutil.copyfileobj(fin, fout, 4 * 1024 * 1024)

        cfg = {
            "__": "*** Generated using tools/gen_update_config.py ***",
            "ab_config": {
                "force_switch_slot": False,
                "property_files": [
                    {"filename": "payload_metadata.bin", "offset": offs["payload.bin"][0], "size": new_meta_size + orig_sig_len},
                    {"filename": "payload.bin", "offset": offs["payload.bin"][0], "size": offs["payload.bin"][1]},
                    {"filename": "payload_properties.txt", "offset": offs["payload_properties.txt"][0], "size": offs["payload_properties.txt"][1]},
                    {"filename": "care_map.pb", "offset": offs["care_map.pb"][0], "size": offs["care_map.pb"][1]},
                    {"filename": "metadata", "offset": offs["META-INF/com/android/metadata"][0], "size": offs["META-INF/com/android/metadata"][1]},
                ],
                "verify_payload_metadata": False,
            },
            "ab_install_type": "NON_STREAMING",
            "name": "N update_applepie",
            "url": "file:///data/update.zip",
        }
        with open(out_json, "w", encoding="utf-8") as jf:
            json.dump(cfg, jf, indent=4)

        print(f"  [OK] Wrote {out_zip} ({os.path.getsize(out_zip)} bytes)")
        print(f"  [OK] Wrote {out_json}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    verify_package(out_zip, out_json)


def main():
    ap = argparse.ArgumentParser(description="ApplePie mini Ultra (APM1688) OTA Firmware Optimizer")
    ap.add_argument("input_zip", help="Original APM1688.zip (or optimized zip with --verify-only)")
    ap.add_argument("verify_json", nargs="?", help="applepie_update.json (used with --verify-only)")
    ap.add_argument("--out-zip", default="APM1688_optimized.zip", help="Output optimized zip path")
    ap.add_argument("--out-json", default="applepie_update.json", help="Output update config json path")
    ap.add_argument("--key", default="", help="Optional path to AOSP testkey.pem (downloads public testkey.pk8 if omitted)")
    ap.add_argument("--verify-only", action="store_true", help="Only run the 5-point verification suite")
    args = ap.parse_args()

    if args.verify_only:
        verify_package(args.input_zip, args.verify_json or args.out_json)
    else:
        optimize(args.input_zip, args.out_zip, args.out_json, args.key)


if __name__ == "__main__":
    main()
