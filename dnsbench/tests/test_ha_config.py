"""Validate the Home Assistant app files against the documented requirements.

Reference: https://contributors.home-assistant.io/apps/reference/configuration/
(checked 2026-12-09, see docs/distribution.md).
"""

import re
import struct
from pathlib import Path

import yaml

import dnsbench

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
REQUIRED = {"name", "version", "slug", "description", "arch"}
KNOWN = REQUIRED | {
    "url",
    "stage",
    "startup",
    "boot",
    "init",
    "timeout",
    "ingress",
    "ingress_port",
    "ingress_entry",
    "ingress_stream",
    "panel_icon",
    "panel_title",
    "panel_admin",
    "host_network",
    "hassio_api",
    "hassio_role",
    "homeassistant_api",
    "auth_api",
    "backup",
    "backup_exclude",
    "options",
    "schema",
    "map",
    "image",
    "ports",
    "ports_description",
    "webui",
    "watchdog",
    "homeassistant",
    "environment",
}
RISKY = {
    "privileged",
    "full_access",
    "docker_api",
    "host_pid",
    "host_ipc",
    "host_uts",
    "host_dbus",
    "devices",
    "kernel_modules",
    "apparmor",
    "ports",
    "image",
    "host_network",
}


def load(p):
    return yaml.safe_load((p).read_text())


def png_size(p):
    data = p.read_bytes()[:24]
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_repository_yaml():
    repo = load(ROOT / "repository.yaml")
    assert repo["name"] and repo["url"].startswith("https://github.com/")


def test_config_yaml_schema():
    cfg = load(APP / "config.yaml")
    assert set(cfg) >= REQUIRED, REQUIRED - set(cfg)
    assert set(cfg) <= KNOWN, set(cfg) - KNOWN
    assert isinstance(cfg["version"], str)
    assert re.fullmatch(r"[a-z0-9_.-]+", cfg["slug"])
    assert set(cfg["arch"]) == {"amd64", "aarch64"}
    assert cfg["startup"] in {"initialize", "system", "services", "application", "once"}
    assert cfg["boot"] in {"auto", "manual", "manual_only"}
    assert cfg["stage"] in {"stable", "experimental", "deprecated"}
    assert 10 <= cfg["timeout"] <= 300


def test_security_posture():
    cfg = load(APP / "config.yaml")
    assert cfg["ingress"] is True and cfg["ingress_port"] == 8099
    for key in RISKY:
        assert not cfg.get(key), f"{key} must not be set"
    assert not cfg.get("hassio_api") and not cfg.get("homeassistant_api")
    docker = (APP / "Dockerfile").read_text()
    assert "DNSBENCH_ALLOWED_CLIENTS=172.30.32.2" in docker
    assert f"DNSBENCH_PORT={cfg['ingress_port']}" in docker


def test_versions_agree():
    cfg = load(APP / "config.yaml")
    py = (APP / "pyproject.toml").read_text()
    assert f'version = "{cfg["version"]}"' in py
    assert dnsbench.__version__ == cfg["version"]
    changelog = (APP / "CHANGELOG.md").read_text()
    first = re.search(r"^## \[?([0-9][^\]\s]*)", changelog, re.M)
    assert first and first.group(1) == cfg["version"]


def test_options_schema_and_translations():
    cfg = load(APP / "config.yaml")
    assert set(cfg["options"]) == set(cfg["schema"])
    tr = load(APP / "translations" / "en.yaml")
    assert set(tr["configuration"]) == set(cfg["options"])
    for v in tr["configuration"].values():
        assert v["name"]


def test_dockerfile_builds_locally_without_published_image():
    cfg = load(APP / "config.yaml")
    assert "image" not in cfg
    docker = (APP / "Dockerfile").read_text()
    assert re.search(r"^ARG BUILD_FROM=ghcr\.io/home-assistant/base-python:\S+", docker, re.M)
    assert "--require-hashes" in docker and "--only-binary=:all:" in docker
    ignore = (APP / ".dockerignore").read_text().split()
    assert "!requirements.lock" in ignore and "!src/" in ignore
    for path in (
        "requirements.lock",
        "src/dnsbench/__main__.py",
        "src/dnsbench/web/static/index.html",
        "src/dnsbench/data/domains.txt",
    ):
        assert (APP / path).exists(), path


def test_presentation_files():
    for name in ("README.md", "DOCS.md", "CHANGELOG.md"):
        assert (APP / name).stat().st_size > 200, name
    w, h = png_size(APP / "icon.png")
    assert w == h == 128
    w, h = png_size(APP / "logo.png")
    assert (w, h) == (250, 100)
