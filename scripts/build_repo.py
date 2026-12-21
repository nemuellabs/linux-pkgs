#!/usr/bin/env python3
"""Build GPG-signed APT and DNF metadata and Cloudflare _redirects using PyGithub."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from github import Auth, Github, GithubException
from github.GitRelease import GitRelease
from github.GitReleaseAsset import GitReleaseAsset


ROOT_DIR = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT_DIR / "packages" / "packages.json"
PUBLIC_DIR = ROOT_DIR / "public"
APT_DIR = PUBLIC_DIR / "apt"
RPM_DIR = PUBLIC_DIR / "rpm"

ARCH_TOKENS: dict[str, tuple[str, ...]] = {
    "deb_x86_64": ("x64", "x86_64", "x86-64", "amd64"),
    "deb_aarch64": ("aarch64", "arm64", "arm-64"),
    "rpm_x86_64": ("x64", "x86_64", "x86-64", "amd64"),
    "rpm_aarch64": ("aarch64", "arm64", "arm-64"),
}


def log(msg: str) -> None:
    print(f"[build-repo] {msg}")


def get_github_client(token: str | None) -> Github:
    if token:
        return Github(auth=Auth.Token(token))
    return Github()


def select_release(releases: Any, allow_prerelease: bool) -> GitRelease:
    fallback_release: GitRelease | None = None
    for rel in releases:
        if rel.draft:
            continue
        if fallback_release is None:
            fallback_release = rel
        if allow_prerelease or not rel.prerelease:
            return rel

    if not allow_prerelease and fallback_release is not None:
        return fallback_release

    raise RuntimeError("No eligible GitHub release found")


def match_assets(
    assets: list[GitReleaseAsset],
    patterns: dict[str, Any] | None = None,
) -> dict[str, GitReleaseAsset]:
    matched: dict[str, GitReleaseAsset] = {}
    slots = list(patterns.keys()) if patterns else list(ARCH_TOKENS.keys())

    for slot in slots:
        tokens = ARCH_TOKENS.get(slot)
        if not tokens:
            continue

        ext = ".deb" if slot.startswith("deb_") else ".rpm"
        for asset in assets:
            name = getattr(asset, "name", "")
            lower = name.lower()
            if lower.endswith(ext) and any(tok in lower for tok in tokens):
                matched[slot] = asset
                break

    return matched


def normalize_sha256(raw_digest: Any) -> str | None:
    if not isinstance(raw_digest, str) or not raw_digest.strip():
        return None
    digest = raw_digest.strip().lower()
    if digest.startswith("sha256:"):
        digest = digest.removeprefix("sha256:")
    if re.fullmatch(r"[0-9a-f]{64}", digest):
        return digest
    return None


def file_hashes(path: Path) -> dict[str, str]:
    data = path.read_bytes()
    return {
        "md5": hashlib.md5(data).hexdigest(),
        "sha1": hashlib.sha1(data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": str(len(data)),
    }


def write_gzip(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as f_in, dest.open("wb") as raw_out:
        with gzip.GzipFile(fileobj=raw_out, mode="wb", mtime=0) as gz_out:
            gz_out.writelines(f_in)


def normalize_version_apt(raw_tag: str) -> str:
    ver = raw_tag.strip()
    if ver.startswith(("v", "V")):
        ver = ver[1:]
    return re.sub(
        r"-(alpha|beta|rc|pre|dev)([.-]?\d*)",
        r"~\1\2",
        ver,
        flags=re.IGNORECASE,
    )


def normalize_version_rpm(raw_tag: str) -> tuple[str, str]:
    ver = raw_tag.strip()
    if ver.startswith(("v", "V")):
        ver = ver[1:]
    match = re.match(r"^([0-9][^_-]*)[_-](.+)$", ver)
    if match:
        upstream, pre = match.group(1), match.group(2)
        pre_clean = re.sub(r"[^A-Za-z0-9.~+]", ".", pre)
        return upstream, f"0.1~{pre_clean}"
    clean_ver = re.sub(r"[^A-Za-z0-9.+~]", ".", ver)
    return clean_ver, "1"


def gpg_sign_file(input_path: Path, output_path: Path, clearsign: bool = False) -> None:
    cmd = ["gpg", "--batch", "--yes", "--armor"]
    if clearsign:
        cmd.extend(["--clearsign", "-o", str(output_path), str(input_path)])
    else:
        cmd.extend(["--detach-sign", "-o", str(output_path), str(input_path)])
    subprocess.run(cmd, check=True)


def build_apt_repo(
    apt_cfg: dict[str, Any],
    deb_entries: list[dict[str, Any]],
) -> list[tuple[str, str]]:
    codename = apt_cfg["codename"]
    suite = apt_cfg["suite"]
    origin = apt_cfg["origin"]
    label = apt_cfg["label"]
    components: list[str] = apt_cfg["components"]
    architectures: list[str] = apt_cfg["architectures"]

    redirects: list[tuple[str, str]] = []
    dists_dir = APT_DIR / "dists" / codename
    dists_dir.mkdir(parents=True, exist_ok=True)

    indexed_files: list[tuple[str, Path]] = []

    for comp in components:
        for arch in architectures:
            bin_dir = dists_dir / comp / f"binary-{arch}"
            bin_dir.mkdir(parents=True, exist_ok=True)

            stanzas: list[str] = []
            for entry in deb_entries:
                if entry["arch"] != arch:
                    continue

                pkg_name = entry["name"]
                filename_rel = f"pool/{comp}/{pkg_name[0]}/{pkg_name}/{entry['filename']}"
                redirects.append((f"/apt/{filename_rel}", entry["download_url"]))
                redirects.append((f"/{filename_rel}", entry["download_url"]))

                installed_size = str(max(1, entry["size"] // 1024))
                lines = [
                    f"Package: {pkg_name}",
                    f"Version: {entry['version']}",
                    f"Architecture: {arch}",
                    "Maintainer: Nemuel Labs <packages@nemuellabs.com>",
                    f"Installed-Size: {installed_size}",
                    "Section: utils",
                    f"Filename: {filename_rel}",
                    f"Size: {entry['size']}",
                ]
                if entry.get("sha256"):
                    lines.append(f"SHA256: {entry['sha256']}")
                if entry.get("html_url"):
                    lines.append(f"Homepage: {entry['html_url']}")
                lines.append(
                    f"Description: {pkg_name} ({entry['tag_name']}) distributed via nemuellabs/linux-pkgs"
                )
                stanzas.append("\n".join(lines))

            packages_path = bin_dir / "Packages"
            packages_gz_path = bin_dir / "Packages.gz"
            content = ("\n\n".join(stanzas) + "\n") if stanzas else ""
            packages_path.write_text(content, encoding="utf-8")
            write_gzip(packages_path, packages_gz_path)

            rel_base = f"{comp}/binary-{arch}"
            indexed_files.append((f"{rel_base}/Packages", packages_path))
            indexed_files.append((f"{rel_base}/Packages.gz", packages_gz_path))

    now_utc = dt.datetime.now(dt.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S UTC")
    release_lines = [
        f"Origin: {origin}",
        f"Label: {label}",
        f"Suite: {suite}",
        f"Codename: {codename}",
        f"Date: {now_utc}",
        f"Architectures: {' '.join(architectures)}",
        f"Components: {' '.join(components)}",
        "Acquire-By-Hash: no",
    ]

    for algo_key, header_name in [("md5", "MD5Sum"), ("sha1", "SHA1"), ("sha256", "SHA256")]:
        release_lines.append(f"{header_name}:")
        for rel_path, full_path in indexed_files:
            info = file_hashes(full_path)
            release_lines.append(f" {info[algo_key]} {int(info['size']):8d} {rel_path}")

    release_path = dists_dir / "Release"
    release_path.write_text("\n".join(release_lines) + "\n", encoding="utf-8")

    gpg_sign_file(release_path, dists_dir / "Release.gpg", clearsign=False)
    gpg_sign_file(release_path, dists_dir / "InRelease", clearsign=True)

    return redirects


def build_rpm_repo(rpm_entries: list[dict[str, Any]]) -> list[tuple[str, str]]:
    redirects: list[tuple[str, str]] = []
    pkg_dir = RPM_DIR / "packages"
    repodata_dir = RPM_DIR / "repodata"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    repodata_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp_dir = Path(tmp_str)
        primary_root = ET.Element(
            "metadata",
            {
                "xmlns": "http://linux.duke.edu/metadata/common",
                "xmlns:rpm": "http://linux.duke.edu/metadata/rpm",
                "packages": str(len(rpm_entries)),
            },
        )
        filelists_root = ET.Element(
            "filelists",
            {
                "xmlns": "http://linux.duke.edu/metadata/filelists",
                "packages": str(len(rpm_entries)),
            },
        )
        other_root = ET.Element(
            "otherdata",
            {
                "xmlns": "http://linux.duke.edu/metadata/other",
                "packages": str(len(rpm_entries)),
            },
        )

        for entry in rpm_entries:
            rel_href = f"packages/{entry['filename']}"
            redirects.append((f"/rpm/{rel_href}", entry["download_url"]))

            pkg_id = entry.get("sha256") or hashlib.sha256(
                f"{entry['name']}:{entry['tag_name']}:{entry['filename']}".encode("utf-8")
            ).hexdigest()
            ver, rel = normalize_version_rpm(entry["tag_name"])

            pkg_el = ET.SubElement(primary_root, "package", {"type": "rpm"})
            ET.SubElement(pkg_el, "name").text = entry["name"]
            ET.SubElement(pkg_el, "arch").text = entry["rpm_arch"]
            ET.SubElement(pkg_el, "version", {"epoch": "0", "ver": ver, "rel": rel})
            ET.SubElement(pkg_el, "checksum", {"type": "sha256", "pkgid": "YES"}).text = pkg_id
            ET.SubElement(pkg_el, "summary").text = f"{entry['name']} ({entry['tag_name']})"
            ET.SubElement(pkg_el, "description").text = (
                f"{entry['name']} release {entry['tag_name']} distributed via nemuellabs/linux-pkgs"
            )
            ET.SubElement(pkg_el, "packager").text = "Nemuel Labs <packages@nemuellabs.com>"
            ET.SubElement(pkg_el, "url").text = entry.get("html_url", "https://nemuellabs.com")
            ET.SubElement(
                pkg_el,
                "size",
                {
                    "package": str(entry["size"]),
                    "installed": str(entry["size"]),
                    "archive": str(entry["size"]),
                },
            )
            ET.SubElement(pkg_el, "location", {"href": rel_href})
            fmt_el = ET.SubElement(pkg_el, "format")
            ET.SubElement(fmt_el, "rpm:license").text = "MIT / Upstream"

            fl_pkg = ET.SubElement(
                filelists_root,
                "package",
                {"pkgid": pkg_id, "name": entry["name"], "arch": entry["rpm_arch"]},
            )
            ET.SubElement(fl_pkg, "version", {"epoch": "0", "ver": ver, "rel": rel})

            ot_pkg = ET.SubElement(
                other_root,
                "package",
                {"pkgid": pkg_id, "name": entry["name"], "arch": entry["rpm_arch"]},
            )
            ET.SubElement(ot_pkg, "version", {"epoch": "0", "ver": ver, "rel": rel})

        primary_xml = tmp_dir / "primary.xml"
        filelists_xml = tmp_dir / "filelists.xml"
        other_xml = tmp_dir / "other.xml"

        ET.ElementTree(primary_root).write(primary_xml, encoding="utf-8", xml_declaration=True)
        ET.ElementTree(filelists_root).write(filelists_xml, encoding="utf-8", xml_declaration=True)
        ET.ElementTree(other_root).write(other_xml, encoding="utf-8", xml_declaration=True)

        primary_gz = repodata_dir / "primary.xml.gz"
        filelists_gz = repodata_dir / "filelists.xml.gz"
        other_gz = repodata_dir / "other.xml.gz"

        write_gzip(primary_xml, primary_gz)
        write_gzip(filelists_xml, filelists_gz)
        write_gzip(other_xml, other_gz)

        now_ts = str(int(dt.datetime.now(dt.timezone.utc).timestamp()))
        repomd_root = ET.Element(
            "repomd",
            {
                "xmlns": "http://linux.duke.edu/metadata/repo",
                "xmlns:rpm": "http://linux.duke.edu/metadata/rpm",
            },
        )

        for data_type, gz_path, raw_path in [
            ("primary", primary_gz, primary_xml),
            ("filelists", filelists_gz, filelists_xml),
            ("other", other_gz, other_xml),
        ]:
            gz_info = file_hashes(gz_path)
            raw_info = file_hashes(raw_path)
            data_el = ET.SubElement(repomd_root, "data", {"type": data_type})
            ET.SubElement(data_el, "location", {"href": f"repodata/{gz_path.name}"})
            ET.SubElement(data_el, "checksum", {"type": "sha256"}).text = gz_info["sha256"]
            ET.SubElement(data_el, "open-checksum", {"type": "sha256"}).text = raw_info["sha256"]
            ET.SubElement(data_el, "size").text = gz_info["size"]
            ET.SubElement(data_el, "open-size").text = raw_info["size"]
            ET.SubElement(data_el, "timestamp").text = now_ts

        repomd_path = repodata_dir / "repomd.xml"
        ET.ElementTree(repomd_root).write(repomd_path, encoding="utf-8", xml_declaration=True)
        gpg_sign_file(repomd_path, repodata_dir / "repomd.xml.asc", clearsign=False)

    return redirects


def main() -> None:
    if not MANIFEST_PATH.exists():
        raise FileNotFoundError(f"Manifest not found: {MANIFEST_PATH}")

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    gh = get_github_client(token)

    deb_entries: list[dict[str, Any]] = []
    rpm_entries: list[dict[str, Any]] = []
    all_redirects: list[tuple[str, str]] = []

    try:
        for pkg in manifest.get("packages", []):
            name = pkg["name"]
            repo_slug = pkg["repo"]
            allow_pre = bool(pkg.get("allow_prerelease", False))
            patterns = pkg.get("asset_patterns", {})

            log(f"Fetching releases for {name} ({repo_slug}) via PyGithub...")
            repo = gh.get_repo(repo_slug)
            rel = select_release(repo.get_releases(), allow_prerelease=allow_pre)
            tag_name = rel.tag_name or "0.0.0"
            html_url = rel.html_url or f"https://github.com/{repo_slug}/releases"
            assets = list(rel.get_assets())
            matched = match_assets(assets, patterns)

            log(
                f"Selected release {tag_name} for {name} "
                f"(matched: {', '.join(matched.keys()) or 'none'})"
            )

            for slot, asset in matched.items():
                asset_name = asset.name
                download_url = asset.browser_download_url
                size = int(getattr(asset, "size", 0) or 0)
                sha256 = normalize_sha256(getattr(asset, "digest", None))

                if not sha256:
                    log(f"Warning: {asset_name} has no valid SHA-256 digest from GitHub")

                if slot in ("deb_x86_64", "deb_aarch64"):
                    arch = "amd64" if slot == "deb_x86_64" else "arm64"
                    deb_entries.append({
                        "name": name,
                        "arch": arch,
                        "tag_name": tag_name,
                        "version": normalize_version_apt(tag_name),
                        "filename": asset_name,
                        "download_url": download_url,
                        "html_url": html_url,
                        "size": size,
                        "sha256": sha256,
                    })
                elif slot in ("rpm_x86_64", "rpm_aarch64"):
                    rpm_arch = "x86_64" if slot == "rpm_x86_64" else "aarch64"
                    rpm_entries.append({
                        "name": name,
                        "rpm_arch": rpm_arch,
                        "tag_name": tag_name,
                        "filename": asset_name,
                        "download_url": download_url,
                        "html_url": html_url,
                        "size": size,
                        "sha256": sha256,
                    })
    except GithubException as exc:
        raise RuntimeError(f"GitHub API error via PyGithub: {exc.status} {exc.data}") from exc
    finally:
        gh.close()

    all_redirects.extend(build_apt_repo(manifest["apt"], deb_entries))
    all_redirects.extend(build_rpm_repo(rpm_entries))

    redirects_path = PUBLIC_DIR / "_redirects"
    redirect_lines = [f"{src}  {dst}  302" for src, dst in all_redirects]
    redirects_path.write_text(
        "\n".join(redirect_lines) + ("\n" if redirect_lines else ""),
        encoding="utf-8",
    )

    log(
        f"Generated APT metadata ({len(deb_entries)} .deb), "
        f"DNF metadata ({len(rpm_entries)} .rpm), "
        f"and {len(all_redirects)} redirects."
    )


if __name__ == "__main__":
    main()
