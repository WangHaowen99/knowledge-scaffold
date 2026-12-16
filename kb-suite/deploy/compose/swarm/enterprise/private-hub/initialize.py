import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

import certifi
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def prepare_tls():
    directory = Path('/tls')
    certificate = directory / 'server.crt'
    key_file = directory / 'server.key'
    now = datetime.now(timezone.utc)
    if not certificate.exists() or not key_file.exists() or (
        x509.load_pem_x509_certificate(certificate.read_bytes()).not_valid_after_utc < now + timedelta(days=30)
    ):
        host = 'skills.example.org'
        private = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(private.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
                .not_valid_after(now + timedelta(days=730))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(private, hashes.SHA256()))
        key_file.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
        certificate.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    roots = Path('/trust/roots.pem')
    roots.write_bytes(Path(certifi.where()).read_bytes() + b'\n' + certificate.read_bytes())
    roots.chmod(0o644)


if __name__ == '__main__':
    os.umask(0o077)
    if Path('/signing/compose.key').exists() != Path('/bundle/compose.enc').exists():
        sys.exit('Restore the matching SkillHub signing and bundle volumes before starting')
    prepare_tls()
    for directory in ('/signing', '/bundle'):
        os.chown(directory, 1000, 19991)
        os.chmod(directory, 0o700)
    os.setgroups([])
    os.setgid(19991)
    os.setuid(1000)
    subprocess.run([sys.executable, '/opt/skillhub/compose-credentials.py', 'prepare-builtin',
                    '--key', '/signing/compose.key', '--ciphertext', '/bundle/compose.enc'], check=True)
