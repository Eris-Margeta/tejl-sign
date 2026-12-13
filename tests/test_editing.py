import pymupdf as fitz
import pytest

from tejl_sign import editing


def test_replace_text_in_unsigned_pdf(doc_pdf):
    spans = editing.list_spans(doc_pdf, 0)
    target = next(s for s in spans if s.text.startswith("Ponuda"))
    editing.replace_span(doc_pdf, target, "Ponuda broj 7")
    with fitz.open(doc_pdf) as doc:
        text = doc[0].get_text().replace("\xa0", " ")
    assert "Ponuda broj 7" in text
    assert "Ponuda broj 1" not in text


def test_delete_text(doc_pdf):
    target = next(s for s in editing.list_spans(doc_pdf, 0) if s.text.startswith("Ovo je"))
    editing.replace_span(doc_pdf, target, "")
    with fitz.open(doc_pdf) as doc:
        assert "testni dokument" not in doc[0].get_text()


def test_refuses_signed_pdf(test_p12, doc_pdf):
    from pathlib import Path

    from tejl_sign import core

    [res] = core.sign_files([str(doc_pdf)], core.SignOptions(signature="test", p12_path=str(test_p12)),
                            lambda _p: "")
    signed = Path(res["signed"])
    span = editing.list_spans(signed, 0)[0]
    with pytest.raises(Exception, match="(?i)sign"):
        editing.replace_span(signed, span, "x")


def test_parse_tounicode():
    cmap = """
    begincmap
    1 begincodespacerange <0000> <FFFF> endcodespacerange
    2 beginbfchar
    <0003> <0020>
    <0024> <0041>
    endbfchar
    1 beginbfrange
    <0044> <0046> <0061>
    endbfrange
    endcmap
    """
    mapping, nbytes = editing.parse_tounicode(cmap)
    assert nbytes == 2
    assert {ch: mapping[ch] for ch in " Aac"} and set(" Aabc") <= set(mapping)
