#!/usr/bin/env python3
"""Generate a Valheim .fwl world-metadata file from scratch.

Equivalent to running the dedicated server with `-world NAME -seed SEED`
for the first time, but works (where the server's `-seed` flag is empirically
broken: see Niflheim 6/2/26).

When the Valheim dedicated server starts and finds a .fwl but no .db, it
treats the .fwl as authoritative seed info and lazily generates terrain
chunks from that seed on first player exploration. So writing just the
.fwl is sufficient to dictate the world's seed.

Format derived from decompiling assembly_valheim.dll (World.SaveWorldMetaData
at line ~95768) + assembly_valheim.dll (ZPackage.Write(string) → BinaryWriter)
+ assembly_utils.dll (GetStableHashCode at line ~5894).

.fwl binary layout:
  int32 payload_size
  --- ZPackage payload begins ---
  int32   version           (currently 37)
  string  name              (7-bit prefix UTF-8)
  string  seedName          (7-bit prefix UTF-8)
  int32   seed              (= seedName.GetStableHashCode())
  int64   uid               (= name.GetStableHashCode() + GenerateUID())
  int32   worldGenVersion   (currently 2)
  bool    needsDB           (1 byte)
  int32   startingGlobalKeysCount
  [string * count] startingGlobalKeys
"""

import argparse
import io
import os
import random
import struct
import sys


WORLD_FILE_VERSION = 37
WORLD_GEN_VERSION = 2


def stable_hash_code(s: str) -> int:
    """Port of Valheim's string.GetStableHashCode() extension.

    Source: assembly_utils.dll, line 5894:
        int num = 5381; int num2 = num;
        for (int i = 0; i < str.Length && str[i] != 0; i += 2) {
            num = ((num << 5) + num) ^ str[i];
            if (i == str.Length - 1 || str[i+1] == '\\0') break;
            num2 = ((num2 << 5) + num2) ^ str[i+1];
        }
        return num + num2 * 1566083941;

    C# int is 32-bit signed, ops wrap modulo 2^32. Reproduce here.
    """
    INT32_MASK = 0xFFFFFFFF

    def to_int32(x: int) -> int:
        x &= INT32_MASK
        if x & 0x80000000:
            x -= 0x100000000
        return x

    num = 5381
    num2 = 5381
    i = 0
    length = len(s)
    while i < length and ord(s[i]) != 0:
        num = (((num << 5) + num) & INT32_MASK) ^ ord(s[i])
        num = to_int32(num)
        if i == length - 1 or ord(s[i + 1]) == 0:
            break
        num2 = (((num2 << 5) + num2) & INT32_MASK) ^ ord(s[i + 1])
        num2 = to_int32(num2)
        i += 2
    result = num + num2 * 1566083941
    return to_int32(result)


def write_7bit_prefixed_string(buf: io.BytesIO, s: str) -> None:
    """.NET BinaryWriter string encoding: 7-bit-prefix-length + UTF-8 bytes."""
    data = s.encode("utf-8")
    n = len(data)
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            buf.write(bytes([b | 0x80]))
        else:
            buf.write(bytes([b]))
            break
    buf.write(data)


def generate_uid(name: str) -> int:
    """Port of Utils.GenerateUID() world-uid use site:
        m_uid = name.GetStableHashCode() + Utils.GenerateUID()
    The Unity GenerateUID() mixes hostname/domain/MAC bits; the exact bits
    don't affect terrain generation (only m_seed does). Use a random int64
    base so the world has a sensibly unique uid.
    """
    rand_part = random.getrandbits(63)  # positive int64
    return ((stable_hash_code(name) + rand_part) & 0xFFFFFFFFFFFFFFFF)


def build_fwl(world_name: str, seed_name: str, *,
              needs_db: bool = False,
              starting_global_keys=None) -> bytes:
    starting_global_keys = list(starting_global_keys or [])
    payload = io.BytesIO()
    payload.write(struct.pack("<i", WORLD_FILE_VERSION))      # 37
    write_7bit_prefixed_string(payload, world_name)
    write_7bit_prefixed_string(payload, seed_name)
    payload.write(struct.pack("<i", stable_hash_code(seed_name)))
    uid = generate_uid(world_name)
    # int64 signed two's-complement
    if uid >= 0x8000000000000000:
        uid -= 0x10000000000000000
    payload.write(struct.pack("<q", uid))
    payload.write(struct.pack("<i", WORLD_GEN_VERSION))       # 2
    payload.write(struct.pack("?", needs_db))                 # needsDB
    payload.write(struct.pack("<i", len(starting_global_keys)))
    for key in starting_global_keys:
        write_7bit_prefixed_string(payload, key)

    payload_bytes = payload.getvalue()
    out = io.BytesIO()
    out.write(struct.pack("<i", len(payload_bytes)))
    out.write(payload_bytes)
    return out.getvalue()


# Mapping of `-preset NAME` → starting global keys the dedicated server
# stamps onto a fresh world when started with that flag. Captured by
# diffing a hardcore-preset world's .fwl against the bare layout.
PRESET_GLOBAL_KEYS = {
    "hardcore": [
        "playerdamage 70",
        "enemydamage 200",
        "eventrate 60",
        "deathskillsreset",
        "deathdeleteitems",
        "nomap",
        "nobossportals",
        "enemyspeedsize 120",
        "enemyleveluprate 140",
        "preset hardcore",
    ],
}


def main():
    ap = argparse.ArgumentParser(description="Generate a Valheim .fwl file with a chosen seed.")
    ap.add_argument("name", help="World name (becomes <name>.fwl filename)")
    ap.add_argument("seed", help="Seed string (e.g. 'ForTheWort'). Empty string = seed 0.")
    ap.add_argument("-o", "--output-dir", default=".", help="Directory to write <name>.fwl to (default: cwd)")
    ap.add_argument("--preset", choices=sorted(PRESET_GLOBAL_KEYS), default=None,
                    help="World modifier preset (sets needsDB + starting global keys, matching dedicated server's -preset flag).")
    ap.add_argument("--global-key", action="append", default=[],
                    help="Add an arbitrary starting global key. Repeatable.")
    ap.add_argument("--needs-db", action="store_true",
                    help="Set needsDB=true (preset already implies this; only needed if you're skipping preset).")
    ap.add_argument("--force", action="store_true", help="Overwrite an existing .fwl")
    ap.add_argument("--dry-run", action="store_true", help="Just print what would be written; don't touch disk")
    args = ap.parse_args()

    keys = []
    needs_db = args.needs_db
    if args.preset:
        keys.extend(PRESET_GLOBAL_KEYS[args.preset])
        needs_db = True
    keys.extend(args.global_key)

    seed_hash = stable_hash_code(args.seed) if args.seed != "" else 0
    payload = build_fwl(args.name, args.seed, needs_db=needs_db, starting_global_keys=keys)
    out_path = os.path.join(args.output_dir, f"{args.name}.fwl")

    print(f"world name:      {args.name}")
    print(f"seed name:       {args.seed!r}")
    print(f"seed (numeric):  {seed_hash}")
    print(f"world gen ver:   {WORLD_GEN_VERSION}")
    print(f"file format ver: {WORLD_FILE_VERSION}")
    print(f"needs DB:        {needs_db}")
    print(f"global keys:     {len(keys)}{(' (preset=' + args.preset + ')') if args.preset else ''}")
    for k in keys:
        print(f"  - {k}")
    print(f"output:          {out_path}")
    print(f"bytes:           {len(payload)}")

    if args.dry_run:
        print("(dry run, nothing written)")
        return 0

    if os.path.exists(out_path) and not args.force:
        print(f"ERROR: {out_path} already exists; pass --force to overwrite", file=sys.stderr)
        return 1

    os.makedirs(args.output_dir, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(payload)
    print(f"✓ wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
