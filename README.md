# InteliCraft actions

GitHub Actions for [Intelicraft](https://github.com/InteliCraft/editor) plugin authors.

## `publish`

Builds a plugin, packs `<id>-<version>.zip`, attests its build provenance,
attaches it to the release and lists it in the
[marketplace](https://plugins.intelicraft.dev):

- the component, for `wasm32-wasip2`, when `plugin.toml` names one;
- every tree-sitter grammar the manifest declares (`[grammars.<name>]`),
  from its repository at its commit, into `grammars/<name>.wasm`.

Add it to your plugin's repository as `.github/workflows/release.yml`:

```yaml
name: Release
on:
  release:
    types: [published]
jobs:
  publish:
    runs-on: ubuntu-latest
    permissions:
      contents: write      # upload the release asset
      id-token: write      # sign the attestation, prove the release to the marketplace
      attestations: write  # store the attestation
    steps:
      - uses: actions/checkout@v5
      - uses: InteliCraft/actions/publish@v1
        with:
          package: my-plugin
```

Then publish a GitHub release whose tag names the version in `plugin.toml`,
such as `v1.0.0`.

A plugin without code (no `component` in `plugin.toml`: languages, themes,
keymaps) leaves `package` out; nothing is built with cargo:

```yaml
      - uses: actions/checkout@v5
      - uses: InteliCraft/actions/publish@v1
```

| Input | Default | |
| --- | --- | --- |
| `package` | | The Cargo package of the plugin. Required when `plugin.toml` names a `component`. |
| `plugin-dir` | `.` | Where `plugin.toml`, `README.md` and `icon.svg` are. |
| `include` | | More files or folders under `plugin-dir` to pack, separated by spaces: what a component reads from its package at run time. |
| `workspace` | `.` | The Cargo workspace to build in. |
| `tag` | the release's tag | Must name the version in `plugin.toml`. |
| `token` | `github.token` | A token that can upload release assets. |
| `marketplace-url` | `https://plugins.intelicraft.dev` | Where to list the release; empty skips it. |

The output `asset` is the packed zip's file name.

### What is packed

```text
plugin.toml
plugin.wasm            the component, under the name plugin.toml gives it
README.md, icon.svg    when plugin-dir has them
languages/xml/…        files plugin.toml declares: `queries` of [[languages]],
                       `path` of [[themes]], [[color-schemes]] and [[keymaps]]
grammars/xml.wasm      one per [grammars.<name>], built from source
grammars/xml.toml      its repository, rev, path, license and toolchain
grammars/xml.LICENSE   the licence text of the grammar's source
…                      the `include` input
```

A declared or included file that does not exist fails the run.

### Grammars

```toml
[grammars.xml]
repository = "https://github.com/tree-sitter-grammars/tree-sitter-xml"
rev = "4b64dd3a03ec002258d6268d712fd93716d6ab57"   # the full commit hash
path = "xml"                                       # optional: the directory holding src/parser.c
```

Don't commit compiled grammars: the action fetches exactly that commit and
compiles `src/parser.c` and `src/scanner.c` the way `tree-sitter build
--wasm` does, with the clang of **wasi-sdk 35.0**. The archive is
downloaded from the wasi-sdk GitHub release, checked against a SHA-256
pinned in `publish/pack.py`, and cached between runs. The same commit
gives the same module on every machine.

The grammar's licence must be one of **MIT, Apache-2.0, BSD-2-Clause,
BSD-3-Clause, ISC, Zlib, Unlicense**; anything else fails the run. It is
read from `tree-sitter.json`, `package.json` or `Cargo.toml` (the
grammar's directory before the repository root), else recognised from the
`LICENSE`/`COPYING` files. A licence file recognised as something the
declaration does not name fails too. The licence and its text go into the
package, and the marketplace shows the repository, commit and licence.

`[grammars.xml]` needs the parser to export `tree_sitter_xml`. A C++
scanner cannot be built.

`cargo xtask plugin-pack <plugin-dir>` in the
[editor repository](https://github.com/InteliCraft/editor) packs the same
zip locally, with the same compiler and licence rules.

### Listing in the marketplace

The last step requests a GitHub OIDC token for the marketplace and sends it
with the tag and the asset's name. The marketplace checks that the token
comes from a registered plugin's repository and from that tag's run,
downloads the asset from the release, checks `plugin.toml` and the build
provenance attestation, and lists the version within seconds. There is no
schedule to wait for.

Register the plugin once, with a pull request to the
[registry](https://github.com/InteliCraft/plugins#publishing-a-plugin).
A release made before the registration is not listed: the step warns, and
re-running the job after the pull request is merged lists it.

## Versions

`v1` follows the newest `v1.x.y` release. Pin a full version or a commit SHA
if you want no surprises.

- **v1.2.0**: lists the release in the marketplace (`marketplace-url`),
  authenticated with the job's OIDC token.
- **v1.1.0**: builds declared grammars with a pinned wasi-sdk and checks
  their licence; packs the files `plugin.toml` declares; `package` is
  optional, for plugins without code.
- **v1.0.0**: builds the component, packs, attests and attaches.

## Licence

MIT OR Apache-2.0.
