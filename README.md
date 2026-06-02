# valheim-seed-fix

**Valheim's dedicated-server `-seed` flag silently doesn't work. This is a pure-Python tool that makes it work.**

[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-6%2F6%20passing-brightgreen.svg)](#verification)

---

## The bug

You boot the official Valheim dedicated server with what the wiki and every Reddit comment tells you to:

```bash
valheim_server.x86_64 \
    -name MyServer -port 2456 -world myworld \
    -password hunter2 -crossplay \
    -preset hardcore -seed ForTheWort     # ← the seed flag you'd expect to work
```

The server boots, generates a world… **with a random seed.** Not `ForTheWort`. Your `.fwl` will say `seedName="9ndgifUeSH"` or whatever else the RNG felt like. The flag is silently ignored on the dedicated-server binary (confirmed against the current Steam build, June 2026).

The accepted workaround in the Valheim modding community is:

> *"You can't seed a headless server. Install the game on a desktop, generate the world client-side, copy the `.fwl` and `.db` to the server."*

That's annoying. You shouldn't need a Windows gaming rig to deterministically seed a Linux dedicated server.

## The fix

This repo writes the `.fwl` file yourself, from scratch, in **~200 lines of pure Python with zero dependencies.** No Unity. No Xvfb. No game install. No BepInEx. Just `struct.pack` + a hand-ported hash function.

When the server boots and finds an existing `.fwl` but no `.db`, it treats the `.fwl` as authoritative and lazily generates terrain from *that* seed on first exploration. So all we need is a correctly-formatted `.fwl`.

```bash
# 1. Stop the server, empty worlds_local/
docker compose down
rm -rf ./config/worlds_local && mkdir -p ./config/worlds_local

# 2. Write a seeded .fwl
./gen-world.sh myworld ForTheWort -o ./config/worlds_local/

# 3. Boot the server normally. -preset etc. still work.
docker compose up -d

# 4. Verify
grep -E "Load world|Setting world modifier|Generating locations" \
    <(docker logs my-server 2>&1)
# →  Load world: myworld (myworld)            ← yours, not regenerated
# →  Setting world modifier preset: hardcore  ← preset stamped by binary
# →  Generating locations                     ← terrain rolling from YOUR seed
```

That's it.

## Install

No package needed. Two files, vanilla Python 3.6+:

```bash
git clone https://github.com/PolyphonyRequiem/valheim-seed-fix.git
cd valheim-seed-fix
chmod +x gen-world.sh gen_world.py
```

Or just curl the script:

```bash
curl -O https://raw.githubusercontent.com/PolyphonyRequiem/valheim-seed-fix/main/gen_world.py
python3 gen_world.py myworld MySeed -o /path/to/worlds_local/
```

## Usage

```text
gen-world.sh <world_name> <seed_string> [-o <output_dir>] [--force] [--dry-run]

  <world_name>       Becomes <world_name>.fwl filename
  <seed_string>      Any string; empty string = numeric seed 0
  -o, --output-dir   Where to write (default: cwd)
  --force            Overwrite an existing .fwl
  --dry-run          Print what would be written; don't touch disk
```

### lloesche/valheim-server (the most common Docker image)

```bash
./gen-world.sh myworld ForTheWort -o ~/valheim/myserver/config/worlds_local/
```

Then in your `.env`:
```
SERVER_NAME=My Server
WORLD_NAME=myworld
SERVER_ARGS=-crossplay -preset hardcore
```

### Bare-metal Steam install

```bash
./gen-world.sh myworld ForTheWort \
    -o ~/.config/unity3d/IronGate/Valheim/worlds_local/
```

## ⚠️ Pitfall: don't pre-stamp world-modifier keys

`gen_world.py` accepts `--preset hardcore` (and `--global-key foo` for arbitrary keys). **Don't use these on a fresh stub.** They set `needsDB=true` + write the preset's global keys into the `.fwl` — which is the *post-save* shape, what the server writes *after* it has already saved both `.fwl` and `.db`.

If you ship a `needsDB=true` `.fwl` with no matching `.db`, the server logs:

```
Failed to load world with name "myworld", data error MissingDB.
```

…and **overwrites your seeded `.fwl` with a fresh random one.** You're back to square one without realizing it.

**Right pattern:** ship a bare seed-only `.fwl` (`needsDB=false`, no keys — the default) and put `-preset hardcore` in `SERVER_ARGS` so the dedicated binary stamps modifier keys itself. The `--preset` flag on `gen_world.py` is there for forensics / round-trip testing only.

## How it works

The seed pipeline inside Valheim is dead simple. From decompiled `assembly_valheim.dll` (the `World` constructor):

```csharp
public World(string name, string seed) {
    m_fileName = (m_name = name);
    m_seedName = seed;
    m_seed = ((!(m_seedName == "")) ? m_seedName.GetStableHashCode() : 0);
    m_uid = name.GetStableHashCode() + Utils.GenerateUID();
    m_worldGenVersion = 2;
}
```

So `seed` is just `seedName.GetStableHashCode()`. That hash is a DJB2 variant (decompiled from `assembly_utils.dll`):

```csharp
public static int GetStableHashCode(this string str) {
    int num = 5381;
    int num2 = num;
    for (int i = 0; i < str.Length && str[i] != 0; i += 2) {
        num = ((num << 5) + num) ^ str[i];
        if (i == str.Length - 1 || str[i+1] == '\0') break;
        num2 = ((num2 << 5) + num2) ^ str[i+1];
    }
    return num + num2 * 1566083941;
}
```

The `.fwl` itself is a 4-byte length-prefixed payload written via `ZPackage` (which wraps `System.IO.BinaryWriter` directly):

| field | type | notes |
|---|---|---|
| `payload_size` | int32 | bytes that follow |
| `version` | int32 | currently **37** |
| `name` | string | .NET `BinaryWriter` 7-bit-prefixed UTF-8 |
| `seedName` | string | ← the seed you actually care about |
| `seed` | int32 | = `GetStableHashCode(seedName)` |
| `uid` | int64 | host-derived; doesn't affect terrain |
| `worldGenVersion` | int32 | currently **2** |
| `needsDB` | bool (1 byte) | **must be false for a fresh stub** |
| `keysCount` | int32 | starting global keys count |
| `keys[]` | string × N | starting global keys |

Terrain chunks live in the `.db` and are generated lazily per zone on first player visit — they aren't in the `.fwl` and don't need to be pre-baked. That's why writing just the metadata header is enough to fully control world generation.

## Verification

The hash port is verified bit-for-bit against a ground-truth `.fwl` written by an unmodified Valheim dedicated server. Test suite (run with `pytest`):

```text
$ pytest tests/ -v
tests/test_gen_world.py::test_stable_hash_code_matches_ground_truth        PASSED
tests/test_gen_world.py::test_stable_hash_code_is_deterministic            PASSED
tests/test_gen_world.py::test_stable_hash_code_is_int32_signed             PASSED
tests/test_gen_world.py::test_fwl_format_matches_ground_truth_except_uid   PASSED
tests/test_gen_world.py::test_fresh_stub_has_needs_db_false_and_no_keys    PASSED
tests/test_gen_world.py::test_version_constants_match_decompiled_source    PASSED
============================== 6 passed in 0.02s ===============================
```

The format test compares against a 204-byte `.fwl` captured from a live `lloesche/valheim-server` container — our output is byte-identical except for the 8 random UID bytes at offset 32..40 (which are by design random and don't affect world generation).

## When this might break

- **Valheim bumps the `.fwl` format version past 37.** The `test_version_constants_match_decompiled_source` test will start failing. Re-decompile `World.SaveWorldMetaData` and bump `WORLD_FILE_VERSION` in `gen_world.py`.
- **Valheim bumps `WorldGenerator` version past 2.** Older seeds may no longer reproduce the same terrain shape. Same fix.
- **Iron Gate finally fixes `-seed` on the dedicated server.** This tool becomes unnecessary. Good outcome.

## Related

- If you want a proper BepInEx server plugin instead, the same decomp findings would let you hook `FejdStartup` / `ZNet` boot and set `World.m_seedName` from the `-seed` arg before world creation. That's the right shape for [Thunderstore](https://valheim.thunderstore.io/). PRs welcome if anyone wants to take that on.
- For the upstream Docker image, see [lloesche/valheim-server-docker](https://github.com/lloesche/valheim-server-docker). A PR to add native `SERVER_SEED` env-var support via this script is on the author's roadmap.

## License

MIT. See [LICENSE](LICENSE).

## Credits

Built by [@PolyphonyRequiem](https://github.com/PolyphonyRequiem) with my partner Starbright (Hermes Agent / Nous Research) on a tools-down June night, after the upstream `-seed` flag silently lied to us one too many times.
