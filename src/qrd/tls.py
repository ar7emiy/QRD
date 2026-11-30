"""Local certificate authority for service-to-service TLS in Docker Compose.

ADK's A2A client only talks plain HTTP to a loopback host; any other peer must use
HTTPS. Locally we create a private CA once, issue each A2A service (lab, studio) its own
certificate for its service name, and give clients a CA bundle (public roots + our CA)
via SSL_CERT_FILE. On a cloud cluster this job moves to managed certificates or a mesh.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import ipaddress
import os
from pathlib import Path
import time

import certifi
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_NAME = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "QRD local development CA")])


def _key():
    return ec.generate_private_key(ec.SECP256R1())


def _pem_key(k) -> bytes:
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption())


@contextmanager
def _lock(path: Path, timeout: float = 30.0):
    """Two services may start at once; only one creates the CA."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            if time.monotonic() > deadline:      # a crashed holder left the lock behind
                path.unlink(missing_ok=True)
                continue
            time.sleep(0.2)
    try:
        yield
    finally:
        os.close(fd)
        path.unlink(missing_ok=True)


def _ensure_ca(tls_dir: Path):
    ca_p, key_p, bundle_p = tls_dir / "ca.pem", tls_dir / "ca-key.pem", tls_dir / "bundle.pem"
    if ca_p.exists() and key_p.exists():
        ca = x509.load_pem_x509_certificate(ca_p.read_bytes())
        ca_key = serialization.load_pem_private_key(key_p.read_bytes(), password=None)
    else:
        now = datetime.now(timezone.utc)
        ca_key = _key()
        ca = (x509.CertificateBuilder().subject_name(CA_NAME).issuer_name(CA_NAME)
              .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
              .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                           content_commitment=False, key_encipherment=False,
                                           data_encipherment=False, key_agreement=False,
                                           encipher_only=False, decipher_only=False), critical=True)
              .sign(ca_key, hashes.SHA256()))
        key_p.write_bytes(_pem_key(ca_key))
        key_p.chmod(0o600)
        ca_p.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    if not bundle_p.exists():
        bundle_p.write_bytes(Path(certifi.where()).read_bytes() + b"\n" + ca_p.read_bytes())
    return ca, ca_key


def _covers(cert_path: Path, hostnames: list[str]) -> bool:
    if not cert_path.exists():
        return False
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        return False
    return set(hostnames) <= set(names) and cert.not_valid_after_utc > datetime.now(timezone.utc) + timedelta(days=1)


def ensure(tls_dir: Path, hostnames: list[str], name: str = "server") -> dict[str, Path]:
    """Create the shared CA if needed and a certificate called ``name`` for ``hostnames``."""
    tls_dir.mkdir(parents=True, exist_ok=True)
    paths = {"ca": tls_dir / "ca.pem", "ca_key": tls_dir / "ca-key.pem", "bundle": tls_dir / "bundle.pem",
             "cert": tls_dir / f"{name}.pem", "key": tls_dir / f"{name}-key.pem"}
    with _lock(tls_dir / ".lock"):
        ca, ca_key = _ensure_ca(tls_dir)
        if _covers(paths["cert"], hostnames) and paths["key"].exists():
            return paths
        now = datetime.now(timezone.utc)
        key = _key()
        sans = [x509.DNSName(h) for h in hostnames] + [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
        cert = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostnames[0])]))
                .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=90))
                .add_extension(x509.SubjectAlternativeName(sans), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                .sign(ca_key, hashes.SHA256()))
        paths["key"].write_bytes(_pem_key(key))
        paths["key"].chmod(0o600)
        paths["cert"].write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return paths
