from __future__ import annotations

import asyncio
import logging
from functools import cached_property
from typing import Optional

from vonage import Auth, Vonage
from vonage_voice import Connect, PhoneEndpoint, Talk

from app.settings import Settings

logger = logging.getLogger(__name__)

TRANSFER_ANNOUNCEMENT = "Please hold while I transfer you to an operator."


def generate_vonage_jwt(settings: Settings) -> Optional[str]:
    """Application JWT for authenticated Vonage GETs (e.g. downloading a
    recording). Returns None if the app credentials are not configured."""
    if not (settings.vonage_application_id and settings.vonage_private_key):
        return None
    from vonage_jwt import JwtClient

    return JwtClient(settings.vonage_application_id, settings.vonage_private_key).generate_application_jwt()


class CallTransferService:
    """Transfers a live Vonage call to a human operator (emergency escalation).

    Uses PUT /v1/calls/{uuid} (action=transfer) with an inline NCCO: Vonage
    tears down the WebSocket leg and bridges the caller to the destination.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def enabled(self) -> bool:
        return self.settings.emergency_transfer_enabled

    def validate(self) -> bool:
        """Forces JWT client creation so a bad/missing private key fails at
        startup instead of during an emergency transfer."""
        if not self.enabled:
            return False
        try:
            self._client  # noqa: B018 — cached_property side effect
            return True
        except Exception:
            logger.exception(
                "Vonage transfer credentials failed to load; emergency transfers WILL fail"
            )
            return False

    @cached_property
    def _client(self) -> Vonage:
        return Vonage(
            Auth(
                application_id=self.settings.vonage_application_id,
                private_key=self.settings.vonage_private_key,
            )
        )

    async def transfer_to_human(self, call_uuid: str) -> None:
        ncco = [
            Talk(text=TRANSFER_ANNOUNCEMENT, language="en-US"),
            Connect(
                endpoint=[PhoneEndpoint(number=self.settings.emergency_transfer_number)],
                from_=self.settings.vonage_number,
            ),
        ]
        # The Vonage SDK is synchronous (requests); run it off the event loop
        # so in-flight audio frames keep moving while the REST call completes.
        await asyncio.to_thread(self._client.voice.transfer_call_ncco, call_uuid, ncco)
