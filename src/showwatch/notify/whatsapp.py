"""WhatsApp notification dispatcher using CallMeBot free personal gateway."""
from __future__ import annotations

import os
import urllib.parse

import httpx

from ..logging_setup import get_logger

log = get_logger(__name__)


class WhatsAppNotifier:
    """Sends WhatsApp alerts directly to personal phone number via CallMeBot gateway."""

    def __init__(self, phone: str, apikey: str | None = None):
        self.phone = phone.strip().replace(" ", "").replace("-", "")
        self.apikey = apikey

    @classmethod
    def from_env(cls) -> WhatsAppNotifier | None:
        phone = os.getenv("WHATSAPP_PHONE")
        apikey = os.getenv("WHATSAPP_APIKEY")
        if not phone:
            return None
        return cls(phone=phone, apikey=apikey)

    async def send(self, title: str, body: str, *, urgent: bool = False, url: str | None = None) -> bool:
        if not self.phone or not self.apikey:
            log.warning("whatsapp_credentials_missing", msg="WHATSAPP_PHONE and WHATSAPP_APIKEY must be set in .env")
            return False

        prefix = "🚨 " if urgent else "🎬 "
        msg = f"{prefix}*{title}*\n\n{body}"
        if url:
            msg += f"\n\n🔗 {url}"

        try:
            encoded_msg = urllib.parse.quote_plus(msg)
            clean_phone = self.phone.replace("+", "")
            callmebot_url = f"https://api.callmebot.com/whatsapp.php?phone={clean_phone}&text={encoded_msg}&apikey={self.apikey}"
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(callmebot_url)
                if resp.status_code == 200:
                    log.info("whatsapp_alert_sent", phone=self.phone)
                    return True
                log.warning("whatsapp_gateway_error", status=resp.status_code, body=resp.text[:100])
                return False
        except Exception as e:
            log.warning("whatsapp_send_failed", error=str(e))
            return False
