"""Tools for publishing modules in a Sonara module directory (``registry.json``).

A directory is a JSON index. Each module lists its releases with the manifest address and the manifest's SHA-256
checksum; Sonara refuses a manifest whose checksum differs. Directories can be signed with an Ed25519 key: the
signature of the exact index bytes goes next to it as ``registry.json.sig``, and servers that set
``SONARA_MODULE_REGISTRY_PUBLIC_KEY`` refuse an index without a valid one.

    sonara-registry keygen registry-key.pem            # prints the public key for SONARA_MODULE_REGISTRY_PUBLIC_KEY
    sonara-registry release manifest.json https://example.org/hello/1.0.0/manifest.json --key registry-key.pem
    sonara-registry sign registry.json --key registry-key.pem     # writes registry.json.sig
    sonara-registry verify registry.json --public-key <base64>

Keep the private key offline; anyone who has it can vouch for modules on servers that trust it.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from sonara_sdk.manifest import SEMVER

INDEX_VERSION = 1


def checksum(data: bytes) -> str:
    """The SHA-256 checksum Sonara compares with a release's ``manifest_sha256``."""
    return hashlib.sha256(data).hexdigest()


def _crypto() -> Any:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise SystemExit("Signing needs the cryptography package: pip install 'sonara-sdk[registry]'") from exc
    return serialization, ed25519


def generate_key() -> tuple[bytes, str]:
    """A new Ed25519 key: ``(private key PEM, public key base64)``."""
    serialization, ed25519 = _crypto()
    key = ed25519.Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())  # fmt: skip
    return pem, public_key_of(pem)


def public_key_of(private_pem: bytes) -> str:
    serialization, _ = _crypto()
    key = serialization.load_pem_private_key(private_pem, password=None)
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def sign(data: bytes, private_pem: bytes) -> str:
    """The base64 Ed25519 signature of ``data``."""
    serialization, ed25519 = _crypto()
    key = serialization.load_pem_private_key(private_pem, password=None)
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        raise TypeError("not an Ed25519 private key")
    return base64.b64encode(key.sign(data)).decode()


def verify(data: bytes, signature: str, public_key: str) -> bool:
    _, ed25519 = _crypto()
    from cryptography.exceptions import InvalidSignature

    key = ed25519.Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key.removeprefix("ed25519:")))
    try:
        key.verify(base64.b64decode(signature.strip()), data)
    except (InvalidSignature, ValueError):
        return False
    return True


def release_entry(manifest_bytes: bytes, manifest_url: str, *, private_pem: bytes | None = None,
                  notes: str | None = None, image: str | None = None, image_digest: str | None = None,
                  released_at: str | None = None) -> dict[str, Any]:  # fmt: skip
    """A ``releases`` item for this manifest, with its checksum (and signature with a key)."""
    manifest = json.loads(manifest_bytes)
    if not manifest_url.startswith("https://"):
        raise ValueError("release manifests must be served over https")
    if not SEMVER.fullmatch(str(manifest.get("version", ""))):
        raise ValueError("the manifest needs a version like 1.2.3")
    entry: dict[str, Any] = {
        "version": manifest["version"],
        "manifest_url": manifest_url,
        "manifest_sha256": checksum(manifest_bytes),
        "sonara_api_version": str(manifest.get("sonara_api_version", "1")),
        "minimum_sonara_version": manifest.get("minimum_sonara_version", "0.1.0"),
    }
    if manifest.get("maximum_sonara_version"):
        entry["maximum_sonara_version"] = manifest["maximum_sonara_version"]
    for key, value in (
        ("released_at", released_at),
        ("notes", notes),
        ("image", image),
        ("image_digest", image_digest),
    ):
        if value:
            entry[key] = value
    if private_pem is not None:
        entry["manifest_signature"] = sign(manifest_bytes, private_pem)
    return entry


def check_index(index: dict[str, Any]) -> list[str]:
    """Problems Sonara would report for this index (entries with problems are skipped there, not fatal)."""
    problems = []
    if index.get("registry_version") != INDEX_VERSION:
        problems.append(f"registry_version must be {INDEX_VERSION}")
    modules = index.get("modules")
    if not isinstance(modules, list):
        return [*problems, "modules must be a list"]
    seen = set()
    for position, module in enumerate(modules):
        where = f"modules[{position}]"
        if not isinstance(module, dict):
            problems.append(f"{where}: not an object")
            continue
        if module.get("id") in seen:
            problems.append(f"{where}: {module.get('id')} is listed twice")
        seen.add(module.get("id"))
        if not module.get("name"):
            problems.append(f"{where}: name is required")
        releases = module.get("releases") or []
        if not releases:
            problems.append(f"{where}: at least one release")
        for r, release in enumerate(releases):
            if not str(release.get("manifest_url", "")).startswith("https://"):
                problems.append(f"{where}.releases[{r}]: manifest_url must be https")
            if len(str(release.get("manifest_sha256", ""))) != 64:
                problems.append(f"{where}.releases[{r}]: manifest_sha256 is required")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sonara-registry", description="Publish modules in a Sonara module directory."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    keygen = commands.add_parser("keygen", help="create a signing key")
    keygen.add_argument("path", type=Path)
    release = commands.add_parser("release", help="print a release entry for a manifest")
    release.add_argument("manifest", type=Path)
    release.add_argument("url", help="the https address the manifest is published at")
    release.add_argument("--key", type=Path)
    release.add_argument("--notes")
    release.add_argument("--image")
    release.add_argument("--image-digest")
    signer = commands.add_parser("sign", help="sign an index (writes <index>.sig)")
    signer.add_argument("index", type=Path)
    signer.add_argument("--key", type=Path, required=True)
    checker = commands.add_parser("verify", help="check an index and its signature")
    checker.add_argument("index", type=Path)
    checker.add_argument("--public-key")
    args = parser.parse_args(argv)

    if args.command == "keygen":
        if args.path.exists():
            print(f"{args.path} exists; not overwriting it", file=sys.stderr)
            return 1
        pem, public = generate_key()
        args.path.write_bytes(pem)
        print(public)
        return 0
    if args.command == "release":
        signing_key = args.key.read_bytes() if args.key else None
        entry = release_entry(args.manifest.read_bytes(), args.url, private_pem=signing_key, notes=args.notes,
                              image=args.image, image_digest=args.image_digest)  # fmt: skip
        print(json.dumps(entry, indent=2))
        return 0
    if args.command == "sign":
        data = args.index.read_bytes()
        problems = check_index(json.loads(data))
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
        Path(str(args.index) + ".sig").write_text(sign(data, args.key.read_bytes()) + "\n", encoding="ascii")
        return 0
    data = args.index.read_bytes()
    problems = check_index(json.loads(data))
    if args.public_key:
        signature = Path(str(args.index) + ".sig").read_text(encoding="ascii")
        if not verify(data, signature, args.public_key):
            problems.append("the signature doesn't match the key")
    print("\n".join(problems) or "ok")
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
