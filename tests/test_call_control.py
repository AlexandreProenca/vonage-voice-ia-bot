import pytest

from app.call_control import TRANSFER_ANNOUNCEMENT, CallTransferService
from app.settings import Settings


class FakeVoiceApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list]] = []

    def transfer_call_ncco(self, uuid: str, ncco: list) -> None:
        self.calls.append((uuid, ncco))


class FakeVonageClient:
    def __init__(self) -> None:
        self.voice = FakeVoiceApi()


def make_settings(**overrides) -> Settings:
    defaults = {
        "openai_api_key": "test",
        "vonage_application_id": "app-id",
        "vonage_private_key": "key.pem",
        "emergency_transfer_number": "18578881057",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_transfer_disabled_without_credentials() -> None:
    assert not CallTransferService(Settings(openai_api_key="test")).enabled
    assert not CallTransferService(make_settings(emergency_transfer_number=None)).enabled
    assert not CallTransferService(make_settings(vonage_application_id=None)).enabled
    assert not CallTransferService(make_settings(vonage_private_key=None)).enabled


def test_transfer_enabled_with_full_config() -> None:
    assert CallTransferService(make_settings()).enabled


@pytest.mark.asyncio
async def test_transfer_to_human_sends_talk_and_connect_ncco() -> None:
    service = CallTransferService(make_settings())
    fake_client = FakeVonageClient()
    service.__dict__["_client"] = fake_client

    await service.transfer_to_human("call-uuid-123")

    assert len(fake_client.voice.calls) == 1
    uuid, ncco = fake_client.voice.calls[0]
    assert uuid == "call-uuid-123"

    talk, connect = ncco
    assert talk.text == TRANSFER_ANNOUNCEMENT
    assert connect.endpoint[0].number == "18578881057"
    assert connect.from_ == "17607090100"


def test_validate_fails_for_unreadable_private_key(caplog) -> None:
    service = CallTransferService(make_settings(vonage_private_key="/nonexistent/key.pem"))
    assert service.enabled
    assert service.validate() is False


def test_validate_false_when_disabled() -> None:
    service = CallTransferService(Settings(openai_api_key="test"))
    assert service.validate() is False
