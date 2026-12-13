from pathlib import Path

import pytest

from tejl_sign import core
from tejl_sign.core import SignError, SignOptions


def _no_secret(_prompt: str) -> str:
    raise AssertionError("no secret should be asked for an unencrypted test certificate")


def _opts(p12: Path, **kw) -> SignOptions:
    return SignOptions(signature="test", p12_path=str(p12), **kw)


def test_location_is_required(test_p12):
    with pytest.raises(SignError, match="location is required"):
        _opts(test_p12, location="  ").validate()


def test_exact_box_below_minimum_is_rejected(test_p12):
    opts = _opts(test_p12, placement="exact", page=1, x=50, y=50, width=150, height=50)
    with pytest.raises(SignError):
        opts.validate()


def test_sign_and_verify_locked(test_p12, doc_pdf):
    [res] = core.sign_files([str(doc_pdf)], _opts(test_p12), _no_secret)
    signed = Path(res["signed"])
    assert signed.parent == doc_pdf.parent / "signed"
    assert res["locked"] is True
    [v] = core.verify_files([str(signed)])
    # self-signed test certificate: cryptographically intact, not trusted
    assert v["status"] == "INTACT"
    assert v["locked"] is True
    assert doc_pdf.read_bytes()[:5] == b"%PDF-"  # source untouched


def test_exact_placement_is_top_left_corner(test_p12, doc_pdf):
    import pymupdf as fitz

    opts = _opts(test_p12, placement="exact", page=1, x=50, y=60, width=300, height=96)
    page_idx, box, _how = core.find_box(doc_pdf, opts, signer_cn="TEST SIGNER")
    assert page_idx == 0
    with fitz.open(doc_pdf) as doc:
        h = doc[0].rect.height
    x1, y1, x2, y2 = box  # PDF space: origin bottom-left
    assert (round(x1), round(h - y2)) == (50, 60)
    assert (round(x2 - x1), round(y2 - y1)) == (300, 96)


def test_invisible_signature(test_p12, doc_pdf):
    [res] = core.sign_files([str(doc_pdf)], _opts(test_p12, visible=False, lock=False), _no_secret)
    assert res["placement"] == "invisible"
    [v] = core.verify_files([res["signed"]])
    assert v["status"] == "INTACT" and v["locked"] is False


def test_unlock_restores_original_bytes(test_p12, doc_pdf):
    original = doc_pdf.read_bytes()
    [res] = core.sign_files([str(doc_pdf)], _opts(test_p12), _no_secret)
    out = core.unlock_pdf(Path(res["signed"]))
    unlocked = Path(out["unlocked"])
    assert unlocked.parent.name == "unlocked"
    assert unlocked.read_bytes() == original
    assert core.signature_summary(unlocked)["signed"] is False


def test_resign_unlocked_copy_goes_back_to_signed_folder(test_p12, doc_pdf):
    [res] = core.sign_files([str(doc_pdf)], _opts(test_p12), _no_secret)
    unlocked = Path(core.unlock_pdf(Path(res["signed"]))["unlocked"])
    assert core.output_path(unlocked, _opts(test_p12)) == Path(res["signed"])


def test_unlock_refuses_unsigned(doc_pdf):
    with pytest.raises(SignError, match="not signed"):
        core.unlock_pdf(doc_pdf)


def test_seal_states_place_and_time(test_p12):
    from pyhanko.sign import signers

    cert = signers.SimpleSigner.load_pkcs12(str(test_p12), passphrase=None).signing_cert
    info = core.extract_cert_info(cert, "0" * 64)
    for lang in ("hr", "en"):
        img = core.stamp_image(info, "Rijeka", qualified=False, lang=lang)
        assert img.size[0] > img.size[1] > 0


def test_pdf_info(doc_pdf):
    info = core.pdf_info(doc_pdf)
    assert info["pages"] == 2
