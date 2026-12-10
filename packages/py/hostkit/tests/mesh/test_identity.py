"""The machine identity: an Ed25519 key and a self-signed cert under <home>/mesh, and its fingerprint."""

import base64
import hashlib
import os
import ssl
import stat

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.x509.oid import NameOID
import pytest
from hostkit.mesh import identity as ident
from hostkit.mesh.wire import MeshError
from hostkit.store import Store


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_creates_an_ed25519_cert_named_after_the_host(store):
    # bug: a wrong key type, or a CN other than the name, makes peers show the wrong machine
    me = ident.load_or_create(store, name="alpha")
    cert = x509.load_pem_x509_certificate(me.cert_pem)
    assert isinstance(cert.public_key(), ed25519.Ed25519PublicKey)
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "alpha"
    assert me.name == "alpha"


def test_fingerprint_is_sha256_base64_without_padding_of_the_der(store):
    # bug: hex, padded base64 or a hash of the PEM text would never match another machine's value
    me = ident.load_or_create(store, name="alpha")
    der = ssl.PEM_cert_to_DER_cert(me.cert_pem.decode())
    expected = base64.b64encode(hashlib.sha256(der).digest()).decode().rstrip("=")
    assert me.fingerprint == f"SHA256:{expected}" == ident.fingerprint(der)
    assert "=" not in me.fingerprint


def test_a_second_load_returns_the_same_identity(store):
    # bug: regenerating the key on every start would break every pairing
    first = ident.load_or_create(store, name="alpha")
    second = ident.load_or_create(store, name="alpha")
    assert second.fingerprint == first.fingerprint and second.cert_pem == first.cert_pem


def test_files_and_folder_are_private(store):
    # bug: a key readable by other users lets them impersonate this machine
    me = ident.load_or_create(store, name="alpha")
    folder = store.home / "mesh"
    assert _mode(folder) == 0o700
    assert _mode(me.key_path) == 0o600 and me.key_path == folder / "key.pem"
    assert _mode(folder / "cert.pem") == 0o644
    assert not list(folder.glob("*.tmp"))


def test_a_loose_key_mode_is_tightened_on_load(store):
    # bug: a key that was loosened (restored from a backup) stays readable
    me = ident.load_or_create(store, name="alpha")
    os.chmod(me.key_path, 0o644)
    ident.load_or_create(store, name="alpha")
    assert _mode(me.key_path) == 0o600


def test_both_files_missing_make_a_new_identity_with_a_matching_pair(store):
    # bug: keeping the old cert next to a new key leaves a cert whose key we do not hold
    first = ident.load_or_create(store, name="alpha")
    first.key_path.unlink()
    first.cert_path.unlink()
    second = ident.load_or_create(store, name="alpha")
    assert second.fingerprint != first.fingerprint
    key = serialization.load_pem_private_key(second.key_path.read_bytes(), None)
    cert = x509.load_pem_x509_certificate(second.cert_pem)
    assert key.public_key().public_bytes_raw() == cert.public_key().public_bytes_raw()


def _drop_key(me, other):
    me.key_path.unlink()


def _drop_cert(me, other):
    me.cert_path.unlink()


def _corrupt_key(me, other):
    me.key_path.write_bytes(b"not a key")


def _swap_cert(me, other):
    me.cert_path.write_bytes(other.cert_pem)


@pytest.mark.parametrize("damage", [_drop_key, _drop_cert, _corrupt_key, _swap_cert])
def test_a_damaged_identity_is_an_error_not_a_new_identity(store, tmp_path, damage):
    # bug: silently replacing the key changes the fingerprint and unpairs every peer without a word
    me = ident.load_or_create(store, name="alpha")
    other = ident.load_or_create(Store(tmp_path / "other", notice=lambda _m: None), name="beta")
    damage(me, other)
    before = (
        me.key_path.exists() and me.key_path.read_bytes(),
        me.cert_path.exists() and me.cert_path.read_bytes(),
    )
    with pytest.raises(MeshError, match="delete"):
        ident.load_or_create(store, name="alpha")
    assert before == (
        me.key_path.exists() and me.key_path.read_bytes(),
        me.cert_path.exists() and me.cert_path.read_bytes(),
    )


def test_a_long_host_name_is_cut_to_fit_a_certificate_name(store):
    # bug: a CN over 64 characters raises ValueError and the CLI prints a traceback
    me = ident.load_or_create(store, name="x" * 100)
    assert me.name == "x" * 63


def test_write_atomic_syncs_the_folder_after_the_rename(tmp_path, monkeypatch):
    # bug: a crash right after the rename can lose the new file's directory entry
    synced = []
    real = os.fsync
    monkeypatch.setattr(
        os, "fsync", lambda fd: (synced.append(stat.S_ISDIR(os.fstat(fd).st_mode)), real(fd))[1]
    )
    ident.write_atomic(tmp_path / "f", b"x", 0o600)
    assert synced == [False, True]
