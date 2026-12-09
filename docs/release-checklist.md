# Release checklist

Publishing (push to `main`, tags, releases, images, any catalogue) needs the
owner's explicit approval each time.

## Owner decisions before the first public release

- [x] **Licence.** MIT (`LICENSE`), chosen 2026-12-09.
- [x] Merge `feat/v0.1.0` into `main` and push (approved 2026-12-09).
- [ ] Decide whether to keep `stage: experimental` for 0.1.0.

## Before every release

- [ ] `make verify` passes from a clean checkout (`git clone … && make setup && make verify`).
- [ ] Version bumped in `dnsbench/config.yaml`, `dnsbench/pyproject.toml`,
      `dnsbench/src/dnsbench/__init__.py`; `dnsbench/CHANGELOG.md` has a new
      top entry (`make ha-check` checks they agree).
- [ ] `make lock-check` and `make wheels-check` pass (both architectures).
- [ ] CI is green on the pull request, including the aarch64 build.
- [ ] Screenshots in `docs/screenshots/` updated if the UI changed (test
      fixtures only, no real measurements, no private addresses or host names).
- [ ] [ha-lab.md](ha-lab.md) procedure run on a test Home Assistant;
      versions and results recorded.
- [ ] No secrets, private IP lists or real measurement results in the diff.

## Publishing (with approval)

- [ ] Merge to `main`, push, tag `v<version>` and create a GitHub release with
      the changelog entry.
- [ ] Users install or update from the repository URL; the Supervisor builds
      locally. No image registry is used for 0.1.x.

## Later (separate decision)

- Prebuilt multi-arch images with `home-assistant/builder` and an `image:` key
  in `config.yaml` (faster installs; needs `packages: write` in a release
  workflow).
- Marketplace: apps are currently not handled there (checked 2026-12-09, see
  [distribution.md](distribution.md)). Re-check before promising anything.
