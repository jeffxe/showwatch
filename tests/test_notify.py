from unittest.mock import AsyncMock, patch

import pytest

from showwatch.notify.base import CompositeNotifier
from showwatch.notify.desktop import DesktopNotifier
from showwatch.notify.telegram import TelegramNotifier


@pytest.mark.asyncio
async def test_composite_notifier_dispatch():
    mock_t = AsyncMock()
    mock_t.send.return_value = True
    mock_d = AsyncMock()
    mock_d.send.return_value = True

    comp = CompositeNotifier([("telegram", mock_t), ("desktop", mock_d)])
    res = await comp.send("Title", "Body", urgent=True)
    assert res == {"telegram": True, "desktop": True}
    mock_t.send.assert_awaited_once_with("Title", "Body", urgent=True, url=None)
    mock_d.send.assert_awaited_once_with("Title", "Body", urgent=True, url=None)


@pytest.mark.asyncio
async def test_composite_notifier_one_fails():
    mock_t = AsyncMock()
    mock_t.send.side_effect = RuntimeError("network error")
    mock_d = AsyncMock()
    mock_d.send.return_value = True

    comp = CompositeNotifier([("telegram", mock_t), ("desktop", mock_d)])
    res = await comp.send("Title", "Body")
    assert res == {"telegram": False, "desktop": True}


@pytest.mark.asyncio
async def test_telegram_send_mock():
    with patch("httpx.AsyncClient.post") as mock_post:
        mock_resp = AsyncMock()
        mock_resp.status_code = 200
        mock_post.return_value = mock_resp

        notifier = TelegramNotifier("123456:FAKE_TOKEN", "123456789")
        ok = await notifier.send("Test Title", "Test Body", url="https://in.bookmyshow.com")
        assert ok is True
        assert mock_post.called
        sent_json = mock_post.call_args[1]["json"]
        assert sent_json["chat_id"] == "123456789"
        assert "Test Title" in sent_json["text"]
        assert "reply_markup" in sent_json


@pytest.mark.asyncio
async def test_desktop_notify_mock():
    with patch("showwatch.notify.desktop.DesktopNotifier._send_sync", return_value=True):
        dn = DesktopNotifier()
        ok = await dn.send("Alert", "Seats open!")
        assert ok is True
