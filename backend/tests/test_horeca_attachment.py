import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import xlrd

from app.routers import horeca_reports
from app.services import scenarios


def test_reply_contains_selected_codes_in_omir_xls(monkeypatch):
    report = SimpleNamespace(scenario_id=1, products=[
        {"key": "one", "code": "001"},
        {"key": "two", "code": "002"},
        {"key": "three", "code": "АБ-3"},
    ])
    monkeypatch.setattr(horeca_reports, "_report", AsyncMock(return_value=report))
    scenario = SimpleNamespace(reply_emails="reply@example.org")
    smtp = SimpleNamespace(sender_name="Sales", sender_email="sales@example.org",
                           host="localhost", port=465, security="SSL", username="")
    db = AsyncMock()
    db.get.side_effect = [scenario, smtp]
    client = Mock()
    monkeypatch.setattr(scenarios.smtplib, "SMTP_SSL", Mock(return_value=client))

    selection = horeca_reports.SendSelection(keys=["one", "three"])
    asyncio.run(horeca_reports.send_report("token", selection, db))

    message = client.send_message.call_args.args[0]
    attachment, = message.iter_attachments()
    assert attachment.get_filename() == "Продажи HoReCa.xls"
    assert attachment.get_content_type() == "application/vnd.ms-excel"
    book = xlrd.open_workbook(file_contents=attachment.get_payload(decode=True))
    sheet = book.sheet_by_name("Товары")
    assert sheet.ncols == 1
    assert sheet.col_values(0) == ["", "001", "АБ-3"]
