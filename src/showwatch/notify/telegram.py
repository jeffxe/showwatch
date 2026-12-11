"""Telegram bot notifier using httpx."""
from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx

from ..logging_setup import get_logger

log = get_logger(__name__)


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = bot_token.strip()
        self.chat_id = str(chat_id).strip()
        self.api_url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"

    @classmethod
    def from_env(cls) -> TelegramNotifier | None:
        token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = os.getenv("TELEGRAM_CHAT_ID")
        if token and chat_id:
            return cls(token, chat_id)
        return None

    async def send(self, title: str, body: str, *, urgent: bool = False, url: str | None = None) -> bool:
        text = f"*{title}*\n\n{body}"
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": False,
            "disable_notification": not urgent,
        }
        if url:
            payload["reply_markup"] = {
                "inline_keyboard": [[{"text": "🎟️ Book / View on BookMyShow", "url": url}]]
            }

        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(self.api_url, json=payload)
            if resp.status_code >= 400:
                # If markdown failed, fallback to plain text without parse_mode
                payload.pop("parse_mode", None)
                payload["text"] = f"{title}\n\n{body}"
                resp2 = await client.post(self.api_url, json=payload)
                if resp2.status_code >= 400:
                    log.error("telegram_send_failed", status=resp2.status_code, body=resp2.text)
                    return False
            return True

    async def send_veto_prompt(self, summary_text: str, veto_seconds: int = 15) -> str:
        """Send order summary with inline buttons 'Pay now' and 'Cancel'.

        Polls for button press up to veto_seconds.
        Returns: 'pay_now', 'cancel', or 'timeout' (which defaults to proceed).
        """
        text = (
            f"⚠️ *ORDER SUMMARY VERIFIED*\n\n"
            f"{summary_text}\n\n"
            f"ShowWatch will proceed to payment in *{veto_seconds}s* unless you cancel."
        )
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "Markdown",
            "reply_markup": {
                "inline_keyboard": [
                    [
                        {"text": "⚡ Pay Now", "callback_data": "pay_now"},
                        {"text": "❌ Cancel", "callback_data": "cancel"},
                    ]
                ]
            },
        }

        async with httpx.AsyncClient(timeout=10.0) as client:
            msg_id = None
            try:
                resp = await client.post(self.api_url, json=payload)
                if resp.status_code < 400:
                    msg_id = resp.json().get("result", {}).get("message_id")
            except Exception as e:
                log.warning("telegram_veto_send_failed", error=str(e))

            if not msg_id:
                await asyncio.sleep(min(veto_seconds, 2))
                return "timeout"

            # Poll getUpdates for callback_query
            get_updates_url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
            loop = asyncio.get_running_loop()
            end_time = loop.time() + veto_seconds
            offset = None

            async def _poll_updates(long_poll_s: int) -> str | None:
                nonlocal offset
                poll_params: dict[str, Any] = {"timeout": long_poll_s}
                if offset is not None:
                    poll_params["offset"] = offset
                decision: str | None = None
                try:
                    up_resp = await client.get(get_updates_url, params=poll_params, timeout=4.0)
                    if up_resp.status_code == 200:
                        updates = up_resp.json().get("result", [])
                        for u in updates:
                            offset = u["update_id"] + 1
                            cq = u.get("callback_query")
                            if not cq:
                                continue
                            ack_url = f"https://api.telegram.org/bot{self.bot_token}/answerCallbackQuery"
                            try:
                                await client.post(ack_url, json={"callback_query_id": cq.get("id")})
                            except Exception:
                                pass
                            cq_msg = cq.get("message")
                            if isinstance(cq_msg, dict) and "message_id" in cq_msg and cq_msg["message_id"] != msg_id:
                                continue
                            data = cq.get("data")
                            if data == "cancel":
                                return "cancel"  # cancel always takes immediate precedence
                            if data == "pay_now":
                                decision = "pay_now"
                except Exception:
                    pass
                return decision

            while loop.time() < end_time:
                action = await _poll_updates(long_poll_s=1)
                if action is not None:
                    return action
                await asyncio.sleep(0.5)

            # Final non-blocking drain so a Cancel tap racing the timeout boundary is never lost
            final_action = await _poll_updates(long_poll_s=0)
            if final_action is not None:
                return final_action

            return "timeout"
