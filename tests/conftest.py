"""Fixtures: a throwaway self-signed PKCS#12 test certificate and a small two-page PDF.

No eOI card, PIN or Certilia middleware is needed to run the tests.
"""

import datetime as dt
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("TEJL_SIGN_CONFIG_DIR", str(tmp_path / "config"))


@pytest.fixture(scope="session")
def test_p12(tmp_path_factory) -> Path:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "TEST SIGNER"),
        x509.NameAttribute(NameOID.COUNTRY_NAME, "HR"),
    ])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=True, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    path = tmp_path_factory.mktemp("cert") / "test.p12"
    path.write_bytes(pkcs12.serialize_key_and_certificates(
        b"test", key, cert, None, serialization.NoEncryption()))
    return path


@pytest.fixture
def doc_pdf(tmp_path) -> Path:
    import pymupdf as fitz

    path = tmp_path / "docs" / "doc.pdf"
    path.parent.mkdir()
    doc = fitz.open()
    for n in (1, 2):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), f"Ponuda broj {n}", fontname="helv", fontsize=14)
        page.insert_text((72, 130), "Ovo je testni dokument za potpisivanje.", fontname="helv", fontsize=11)
        page.insert_text((380, 700), "M.P.", fontname="helv", fontsize=11)
    doc.save(path)
    doc.close()
    return path
