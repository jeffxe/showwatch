from unittest.mock import AsyncMock, patch

import pytest

from showwatch.notify.whatsapp import WhatsAppNotifier


@pytest.mark.asyncio
async def test_whatsapp_notifier_send():
    notifier = WhatsAppNotifier(phone="+919876543210", apikey="test_api_key")

    mock_resp = AsyncMock(status_code=200)
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.get.return_value = mock_resp

    with patch("httpx.AsyncClient", return_value=mock_client):
        ok = await notifier.send("Match Found", "Avengers: Doomsday show available", urgent=True)
        assert ok is True
        mock_client.__aenter__.return_value.get.assert_called_once()
        call_url = mock_client.__aenter__.return_value.get.call_args[0][0]
        assert "919876543210" in call_url
        assert "test_api_key" in call_url

@pytest.mark.asyncio
async def test_whatsapp_notifier_missing_credentials():
    notifier = WhatsAppNotifier(phone="", apikey="")
    ok = await notifier.send("Test", "Body")
    assert ok is False
