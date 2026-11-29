"""Real-document track: scoring/normalisation must be right before any accuracy number means anything."""

from __future__ import annotations

from docflow.realdocs.benchmark import norm_company, norm_date, parse_money, score


def test_money_parser_handles_local_conventions() -> None:
    assert parse_money("193.00") == 193.0
    assert parse_money("60.000") == 60000.0  # Indonesian thousands separator (CORD)
    assert parse_money("1,591,600") == 1591600.0
    assert parse_money("RM 9.50") == 9.5
    assert parse_money("1.234,56") == 1234.56
    assert parse_money("") is None


def test_date_and_company_normalisation() -> None:
    assert norm_date("15/01/2019") == "2019-01-15"  # day-first gold
    assert norm_date("2019-01-15", dayfirst=False) == "2019-01-15"
    assert norm_company("OJC Marketing Sdn. Bhd.") == norm_company("OJC MARKETING SDN BHD")


def test_score_excludes_missing_gold_and_checks_values() -> None:
    gold = {"merchant_name": "OJC MARKETING SDN BHD", "receipt_date": "15/01/2019", "total": "193.00"}
    pred = {"merchant_name": "OJC Marketing Sdn Bhd", "receipt_date": "2019-01-15", "total": 193}
    assert score(pred, gold) == {"merchant_name": True, "receipt_date": True, "total": True}
    assert score({"total": 60.0}, {"total": "60.000"}) == {"total": False}  # 60 != 60,000
    assert score({"total": 5}, {"total": None}) == {"total": None}


async def test_image_upload_without_docintel_is_a_clear_error() -> None:
    import pytest

    from docflow.config import Settings
    from docflow.ingest.loaders import load_document_async

    with pytest.raises(ValueError, match="AZURE_DOCINTEL_ENDPOINT"):
        await load_document_async("receipt.jpg", b"\xff\xd8\xff...", Settings(_env_file=None))
    assert await load_document_async("a.txt", b"hello", Settings(_env_file=None)) == "hello"
