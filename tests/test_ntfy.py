from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from showwatch.notify.base import CompositeNotifier
from showwatch.notify.ntfy import NtfyNotifier


@pytest.mark.asyncio
async def test_ntfy_send_strips_non_ascii_title():
    notifier = NtfyNotifier(topic="showwatch-test-topic")
    mock_resp = MagicMock(status_code=200, text="ok")
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.post.return_value = mock_resp

    with patch("httpx.AsyncClient", return_value=mock_client):
        ok = await notifier.send("🚨 Scan UPI QR code now\nLine2", "Body text 🎉", urgent=True)
        assert ok is True
        call_kwargs = mock_client.__aenter__.return_value.post.call_args.kwargs
        headers = call_kwargs["headers"]
        headers["Title"].encode("ascii")  # must be pure ASCII without emojis/newlines
        assert "Scan UPI QR code now" in headers["Title"]
        assert "\n" not in headers["Title"]
        assert headers["Priority"] == "5"


@pytest.mark.asyncio
async def test_ntfy_send_image_puts_png_and_headers(tmp_path):
    img = tmp_path / "latest_upi_qr.png"
    png_bytes = b"\x89PNG\r\n\x1a\nfakepngpayload"
    img.write_bytes(png_bytes)

    notifier = NtfyNotifier(topic="showwatch-test-topic")
    mock_resp = MagicMock(status_code=200, text="ok")
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.put.return_value = mock_resp

    with patch("httpx.AsyncClient", return_value=mock_client):
        ok = await notifier.send_image(img, "Scan UPI QR - Avengers 🎉", "Karpagam EPIQ\n04:57 left", urgent=True)
        assert ok is True
        put_mock = mock_client.__aenter__.return_value.put
        put_mock.assert_called_once()
        assert put_mock.call_args.args[0] == "https://ntfy.sh/showwatch-test-topic"
        assert put_mock.call_args.kwargs["content"] == png_bytes
        hdrs = put_mock.call_args.kwargs["headers"]
        assert hdrs["Filename"] == "latest_upi_qr.png"
        assert hdrs["Priority"] == "5"
        assert "Scan UPI QR - Avengers" in hdrs["Title"]
        assert "Karpagam EPIQ 04:57 left" == hdrs["Message"]


@pytest.mark.asyncio
async def test_composite_send_image_forwards_to_ntfy(tmp_path):
    img = tmp_path / "qr.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")

    ntfy = NtfyNotifier(topic="showwatch-test-topic")
    ntfy.send_image = AsyncMock(return_value=True)
    dummy = MagicMock(spec=["send"])  # no send_image

    comp = CompositeNotifier([("dummy", dummy), ("ntfy", ntfy)])
    res = await comp.send_image(img, "QR Title", "QR Caption", urgent=True)
    assert res == {"ntfy": True}
    ntfy.send_image.assert_awaited_once_with(img, "QR Title", "QR Caption", urgent=True)


@pytest.mark.asyncio
async def test_ntfy_send_image_attaches_upi_action_button(tmp_path):
    img = tmp_path / "latest_upi_qr.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")

    notifier = NtfyNotifier(topic="showwatch-test-topic")
    mock_resp = MagicMock(status_code=200, text="ok")
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.put.return_value = mock_resp

    upi_uri = "upi://pay?pa=bookmyshow@axis&pn=BookMyShow&am=1120.00&cu=INR"
    with patch("httpx.AsyncClient", return_value=mock_client):
        ok = await notifier.send_image(
            img,
            "Scan or Tap UPI - Avengers",
            "Karpagam Luxon",
            urgent=True,
            action_url=upi_uri,
            action_label="Open UPI App",
        )
        assert ok is True
        hdrs = mock_client.__aenter__.return_value.put.call_args.kwargs["headers"]
        assert hdrs["Click"] == upi_uri
        assert 'view, "Open UPI App"' in hdrs["Actions"]
        assert upi_uri in hdrs["Actions"]
