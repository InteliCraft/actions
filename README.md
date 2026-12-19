# InteliCraft actions

GitHub Actions for [Intelicraft](https://github.com/InteliCraft/editor) plugin authors.

## `publish`

Builds a plugin for `wasm32-wasip2`, packs `<id>-<version>.zip`, attests its
build provenance and attaches it to the release. Add it to your plugin's
repository as `.github/workflows/release.yml`:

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
      id-token: write      # sign the attestation
      attestations: write  # store the attestation
    steps:
      - uses: actions/checkout@v5
      - uses: InteliCraft/actions/publish@v1
        with:
          package: my-plugin
```

Then publish a GitHub release whose tag names the version in `plugin.toml`,
such as `v1.0.0`.

| Input | Default | |
| --- | --- | --- |
| `package` | (required) | The Cargo package of the plugin. |
| `plugin-dir` | `.` | Where `plugin.toml`, `README.md` and `icon.svg` are. |
| `include` | | More files or folders under `plugin-dir` to pack, separated by spaces, such as `grammar`. |
| `workspace` | `.` | The Cargo workspace to build in. |
| `tag` | the release's tag | Must name the version in `plugin.toml`. |
| `token` | `github.token` | A token that can upload release assets. |

The output `asset` is the packed zip's file name.

To list the plugin in the marketplace, add it to the
[registry](https://github.com/InteliCraft/plugins#publishing-a-plugin).

## Versions

`v1` follows the newest `v1.x.y` release. Pin a full version or a commit SHA
if you want no surprises.

## Licence

MIT OR Apache-2.0.
