"""This machine's identity: an Ed25519 key and a self-signed cert (CN = hostname) under <home>/mesh.

The cert is never validated by a CA: peers know it by its fingerprint, learned while pairing.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import fcntl
import hashlib
import os
import socket
import ssl
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.x509.oid import NameOID

from hostkit.mesh.wire import MAX_NAME, MeshError

VALID_DAYS = 3650


@dataclass(frozen=True)
class Identity:
    name: str
    cert_pem: bytes
    key_path: Path
    fingerprint: str

    @property
    def cert_path(self) -> Path:
        return self.key_path.with_name("cert.pem")


def fingerprint(cert_der: bytes) -> str:
    """`SHA256:` and the base64 (no padding) of the SHA-256 of the DER cert."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(cert_der).digest()).decode().rstrip("=")


def mesh_dir(store) -> Path:
    folder = Path(store.home) / "mesh"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


@contextlib.contextmanager
def locked(folder: Path):
    """An exclusive lock on <folder>/.lock: one writer of the mesh files at a time."""
    fd = os.open(folder / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing drops the lock


def write_atomic(path: Path, data: bytes, mode: int) -> None:
    """Write beside `path` with the final mode from the start, fsync, then rename over it."""
    tmp = path.with_name(path.name + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), mode)  # the umask must not loosen or tighten it
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)  # the rename itself survives a crash only once the folder is synced
        finally:
            os.close(dir_fd)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise


def _create(name: str, key_path: Path, cert_path: Path) -> None:
    name = name.strip()[:MAX_NAME].strip()
    if not name or not name.isprintable():
        name = "dock"
    key = ed25519.Ed25519PrivateKey.generate()
    try:
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=VALID_DAYS))
            .sign(key, None)
        )
    except ValueError as e:
        raise MeshError(f"cannot make a certificate for the machine name '{name}': {e}") from e
    write_atomic(
        key_path,
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        0o600,
    )
    write_atomic(cert_path, cert.public_bytes(serialization.Encoding.PEM), 0o644)


def _check(folder: Path, key_path: Path, cert_path: Path) -> None:
    """MeshError unless the key and the cert are readable and the cert belongs to the key."""
    reset = f"to start over (every peer has to pair again) delete {folder}"
    for path in (key_path, cert_path):
        if not path.exists():
            raise MeshError(f"{path} is missing but its twin exists; {reset}")
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), None)
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        same = key.public_key().public_bytes_raw() == cert.public_key().public_bytes_raw()
    except (OSError, ValueError, TypeError, AttributeError) as e:
        raise MeshError(
            f"the identity in {folder} is unreadable or corrupt ({type(e).__name__}); {reset}"
        ) from e
    if not same:
        raise MeshError(f"the certificate in {folder} does not belong to its key; {reset}")


def load_or_create(store, name: str | None = None) -> Identity:
    """The identity in <home>/mesh, made on first use (only when both files are missing: a damaged identity is
    an error, never silently replaced). `name` is the hostname unless given (tests)."""
    folder = mesh_dir(store)
    key_path, cert_path = folder / "key.pem", folder / "cert.pem"
    with locked(folder):
        if not key_path.exists() and not cert_path.exists():
            _create(name or socket.gethostname() or "dock", key_path, cert_path)
        else:
            _check(folder, key_path, cert_path)
        os.chmod(key_path, 0o600)
    return _identity(key_path, cert_path)


def _identity(key_path: Path, cert_path: Path) -> Identity:
    cert_pem = cert_path.read_bytes()
    cert = x509.load_pem_x509_certificate(cert_pem)
    cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    return Identity(
        name=str(cn),
        cert_pem=cert_pem,
        key_path=key_path,
        fingerprint=fingerprint(ssl.PEM_cert_to_DER_cert(cert_pem.decode())),
    )


def read_only(store) -> Identity:
    """The identity already in <home>/mesh, read as it is: no folder is made, no lock taken, no mode changed.
    MeshError when it is missing or damaged."""
    folder = Path(store.home) / "mesh"
    key_path, cert_path = folder / "key.pem", folder / "cert.pem"
    if not key_path.exists() and not cert_path.exists():
        raise MeshError(f"no identity in {folder}")
    _check(folder, key_path, cert_path)
    try:
        return _identity(key_path, cert_path)
    except (OSError, ValueError, IndexError) as e:
        raise MeshError(f"the identity in {folder} is unreadable or corrupt ({type(e).__name__})") from e


def cert_expiry(ident: Identity) -> datetime.datetime:
    """When the certificate stops being valid (UTC)."""
    return x509.load_pem_x509_certificate(ident.cert_pem).not_valid_after_utc
