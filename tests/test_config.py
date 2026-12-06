import pytest
from pydantic import ValidationError

from app.config import Settings


def test_missing_required_setting_fails(monkeypatch):
    monkeypatch.delenv('GEMINI_API_KEY')
    with pytest.raises(ValidationError):
        Settings()


def test_placeholder_value_fails(monkeypatch):
    monkeypatch.setenv('META_ACCESS_TOKEN', 'replace_me')
    with pytest.raises(ValidationError):
        Settings()


def test_blank_chat_key_means_disabled(monkeypatch):
    monkeypatch.setenv('CHAT_API_KEY', '  ')
    assert Settings().chat_api_key is None
