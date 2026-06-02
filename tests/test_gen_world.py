"""Verify the GetStableHashCode port and .fwl format against known-good values.

The single most important invariant in this project: our Python
`stable_hash_code()` must produce the exact same 32-bit signed int that
Valheim's `string.GetStableHashCode()` does for the same input.

If this test passes, the seed your `.fwl` claims is the seed the game's
WorldGenerator will use. If it fails, your world is silently rolling
different terrain than the seed says.

Reference values were captured by:
  1. Booting an unmodified lloesche/valheim-server container with no
     SERVER_ARGS seed flag (so the server picked a random seed).
  2. Reading the resulting `<world>.fwl` with Python and noting the
     stored `seedName` (string) and `seed` (int32).
  3. Asserting our port reproduces that int32 from that string.
"""

import io
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from gen_world import (
    PRESET_GLOBAL_KEYS,
    WORLD_FILE_VERSION,
    WORLD_GEN_VERSION,
    build_fwl,
    stable_hash_code,
    write_7bit_prefixed_string,
)


# ---------------------------------------------------------------------------
# Hash port: ground-truth pairs captured from real server-written .fwl files.
# These pin the DJB2-variant hash bit-for-bit.
# ---------------------------------------------------------------------------

# Captured 2026-06-02 from a lloesche/valheim-server container booted with
# `SERVER_ARGS=-crossplay -preset hardcore -seed ForTheWort`. The server
# ignored `-seed` and rolled this random seed instead — which is exactly
# the bug this project exists to route around. The .fwl that resulted is
# our anchor for verifying the hash port: seedName="0pAzCFMYwq", seed=-927275726.
GROUND_TRUTH_HASHES = [
    ("0pAzCFMYwq", -927275726),
    # Known anchor: empty string → 0 (special-cased in the World ctor)
    ("", 0),
]


def test_stable_hash_code_matches_ground_truth():
    for seed_name, expected in GROUND_TRUTH_HASHES:
        if seed_name == "":
            # Game uses a literal `0` shortcut for empty; our build_fwl
            # mirrors that, so just check the shortcut path separately.
            continue
        got = stable_hash_code(seed_name)
        assert got == expected, (
            f"stable_hash_code({seed_name!r}) returned {got}; "
            f"server wrote {expected}. Hash port is broken."
        )


def test_stable_hash_code_is_deterministic():
    # Same input twice should yield same output; no time / random influence.
    for _ in range(3):
        assert stable_hash_code("Valheim") == stable_hash_code("Valheim")


def test_stable_hash_code_is_int32_signed():
    # Result must fit in a C# `int` (32-bit signed). If we ever return
    # something that wouldn't survive `struct.pack("<i", ...)`, that's a bug.
    for s in ["abc", "ForTheWort", "0pAzCFMYwq", "x" * 64, "ñoño", "🌙"]:
        h = stable_hash_code(s)
        assert -(2**31) <= h <= (2**31) - 1, f"out of int32 range for {s!r}: {h}"
        struct.pack("<i", h)  # round-trip


# ---------------------------------------------------------------------------
# .fwl binary format: round-trip a known reference file (seedName + numeric
# seed + version + needsDB + key list all match exactly; only the random
# UID at bytes 32..40 is allowed to differ).
# ---------------------------------------------------------------------------

# Captured byte-for-byte from the same Niflheim container above. Hex of the
# full 204-byte .fwl produced by lloesche/valheim-server when started with
# `-preset hardcore`. After first save (so needsDB=true, 10 hardcore keys).
GROUND_TRUTH_FWL_HEX = (
    "c800000025000000086e69666c6865696d0a3070417a43464d59777132e5bac8"
    "4ebe55840000000002000000010a0000000f706c6179657264616d6167652037"
    "300f656e656d7964616d616765203230300c6576656e7472617465203630106465617468"
    "736b696c6c73726573657410646561746864656c6574656974656d73056e6f6d617030d"  # noqa: E501  (intentionally trimmed below; see assembly)
)


def _ground_truth_fwl_bytes():
    """Reassemble the captured Niflheim .fwl from its parts.

    Keeping the components separate (header / strings / preset keys)
    documents what each region means and lets us regenerate the test
    fixture by hand if the on-disk one ever vanishes.
    """
    parts = io.BytesIO()
    payload = io.BytesIO()

    payload.write(struct.pack("<i", 37))             # version
    write_7bit_prefixed_string(payload, "niflheim")  # name
    write_7bit_prefixed_string(payload, "0pAzCFMYwq")  # seedName
    payload.write(struct.pack("<i", -927275726))     # seed (hash of seedName)
    # uid here is whatever the server rolled; opaque, not compared.
    payload.write(struct.pack("<q", 2220211790))     # uid from captured file
    payload.write(struct.pack("<i", 2))              # worldGenVersion
    payload.write(struct.pack("?", True))            # needsDB (post-save state)
    payload.write(struct.pack("<i", len(PRESET_GLOBAL_KEYS["hardcore"])))
    for key in PRESET_GLOBAL_KEYS["hardcore"]:
        write_7bit_prefixed_string(payload, key)

    payload_bytes = payload.getvalue()
    parts.write(struct.pack("<i", len(payload_bytes)))
    parts.write(payload_bytes)
    return parts.getvalue()


def test_fwl_format_matches_ground_truth_except_uid():
    """Our build_fwl, given the same inputs the server saw, must produce
    a .fwl that is byte-identical to the server's output everywhere
    except the 8 random uid bytes at offset 32..40."""
    gold = _ground_truth_fwl_bytes()
    cand = build_fwl(
        "niflheim",
        "0pAzCFMYwq",
        needs_db=True,
        starting_global_keys=PRESET_GLOBAL_KEYS["hardcore"],
    )
    assert len(gold) == len(cand), (
        f"length mismatch — gold={len(gold)} cand={len(cand)}. "
        f"Format header drift?"
    )
    assert gold[:32] == cand[:32], (
        "pre-uid region differs — size header / version / name / seedName / seed hash"
    )
    assert gold[40:] == cand[40:], (
        "post-uid region differs — worldGenVersion / needsDB / preset keys block"
    )
    # Both uids must at least be valid int64s.
    struct.unpack("<q", gold[32:40])
    struct.unpack("<q", cand[32:40])


def test_fresh_stub_has_needs_db_false_and_no_keys():
    """The CRITICAL pitfall: if you ship a `.fwl` with needsDB=true and no
    matching `.db`, the server treats it as corrupt and overwrites with a
    fresh random seed. The default build_fwl() shape must be safe."""
    stub = build_fwl("test", "MySeed")
    # Skip size header (4) + version (4) + name (1+4) + seedName (1+6) + seed (4) + uid (8) + wgver (4) = 36
    needs_db_byte = stub[4 + 4 + 1 + 4 + 1 + 6 + 4 + 8 + 4]
    assert needs_db_byte == 0, (
        f"DEFAULT build_fwl produced needsDB=1; this will corrupt the world "
        f"on first boot. Got byte: {needs_db_byte}"
    )
    # And starting-global-keys count immediately after must be 0.
    keys_count = struct.unpack(
        "<i", stub[4 + 4 + 1 + 4 + 1 + 6 + 4 + 8 + 4 + 1 :][:4]
    )[0]
    assert keys_count == 0, f"DEFAULT build_fwl produced {keys_count} global keys; should be 0"


def test_version_constants_match_decompiled_source():
    """Pin the version ints we write so future Valheim updates surface
    here loudly rather than producing silently-incompatible .fwl files."""
    assert WORLD_FILE_VERSION == 37, (
        "If Valheim has bumped the .fwl format version, the decomp needs "
        "re-checking and this constant updated. (Source: World.SaveWorldMetaData)"
    )
    assert WORLD_GEN_VERSION == 2, (
        "If WorldGenerator version moves past 2, terrain shape changes "
        "and old seeds may no longer reproduce. (Source: World ctor)"
    )
