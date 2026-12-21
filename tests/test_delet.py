# ruff: noqa: S101
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import delet


def make_config(**overrides):
    config = {
        "guild": "guild-id",
        "token": "test-token",
        "mode": "regex",
        "match_regex": "match",
        "match_users": ["author-id"],
        "ignore_channels": [],
        "archival_enabled": False,
    }
    config.update(overrides)
    return config


def make_channel(channel_id="channel-id", name="general"):
    return {
        "id": channel_id,
        "name": name,
        "type": delet.GUILD_TEXT_CHANNEL_TYPE,
        "last_message_id": "100",
    }


def make_message(message_id="99", content="match"):
    return {
        "id": message_id,
        "content": content,
        "author": {"id": "author-id", "username": "author"},
    }


@pytest.fixture()
def harness(monkeypatch, tmp_path):
    channel = make_channel()
    mocks = SimpleNamespace(
        get_channels=Mock(return_value=[channel]),
        get_threads=Mock(return_value=None),
        check_access=Mock(return_value=True),
        get_messages=Mock(return_value=[]),
        delete_message=Mock(return_value=True),
        archive_message=Mock(return_value=True),
    )
    monkeypatch.setattr(delet, "discordapi_get_channel_batch", mocks.get_channels)
    monkeypatch.setattr(delet, "discordapi_get_thread_batch", mocks.get_threads)
    monkeypatch.setattr(delet, "discordapi_check_channel_access", mocks.check_access)
    monkeypatch.setattr(delet, "discordapi_get_messages_batch", mocks.get_messages)
    monkeypatch.setattr(delet, "discordapi_delete_message", mocks.delete_message)
    monkeypatch.setattr(delet, "archive_message_csv", mocks.archive_message)

    def run(*, config=None, args=None):
        config_path = tmp_path / "config.json"
        config_path.write_text(
            json.dumps(make_config() if config is None else config),
            encoding="utf-8",
        )
        monkeypatch.setattr(delet, "CONFIG_FNAME", str(config_path))
        monkeypatch.setattr(sys, "argv", ["delet.py", *(args or [])])
        delet.main()

    return SimpleNamespace(run=run, mocks=mocks, channel=channel)


def test_successful_delete_is_archived_and_counts_toward_limit(harness, caplog):
    first_message = make_message("99")
    harness.mocks.get_messages.return_value = [first_message, make_message("98")]
    config = make_config(archival_enabled=True, archival_file="archive.csv")

    harness.run(config=config, args=["--limit", "1"])

    harness.mocks.delete_message.assert_called_once()
    harness.mocks.archive_message.assert_called_once_with(
        harness.channel,
        first_message,
        "archive.csv",
    )
    assert harness.mocks.get_messages.call_count == 1
    assert "LIMIT REACHED: 1 messages deleted" in caplog.text


def test_failed_delete_is_not_archived_or_counted_toward_limit(harness, caplog):
    failed_message = make_message("99")
    deleted_message = make_message("98")
    harness.mocks.get_messages.return_value = [failed_message, deleted_message]
    delete_results = [False] * delet.MAX_API_ATTEMPTS + [True]
    harness.mocks.delete_message.side_effect = delete_results
    config = make_config(archival_enabled=True, archival_file="archive.csv")

    harness.run(config=config, args=["--limit", "1"])

    assert harness.mocks.delete_message.call_count == len(delete_results)
    harness.mocks.archive_message.assert_called_once_with(
        harness.channel,
        deleted_message,
        "archive.csv",
    )
    assert "FAILED to delete message 99 after 5 attempts" in caplog.text
    assert "LIMIT REACHED: 1 messages deleted" in caplog.text


def test_failed_delete_does_not_trigger_limit(harness, caplog):
    batches = [[make_message()], []]
    harness.mocks.get_messages.side_effect = batches
    harness.mocks.delete_message.return_value = False
    config = make_config(archival_enabled=True, archival_file="archive.csv")

    harness.run(config=config, args=["--limit", "1"])

    assert harness.mocks.delete_message.call_count == delet.MAX_API_ATTEMPTS
    assert harness.mocks.get_messages.call_count == len(batches)
    harness.mocks.archive_message.assert_not_called()
    assert "LIMIT REACHED" not in caplog.text


def test_dry_run_counts_matches_without_deleting_or_archiving(harness, caplog):
    harness.mocks.get_messages.return_value = [make_message("99"), make_message("98")]
    config = make_config(archival_enabled=True, archival_file="archive.csv")

    harness.run(config=config, args=["--dryrun", "--limit", "1"])

    harness.mocks.delete_message.assert_not_called()
    harness.mocks.archive_message.assert_not_called()
    assert harness.mocks.get_messages.call_count == 1
    assert "LIMIT REACHED: 1 messages matched during dry run" in caplog.text


def test_message_fetch_stops_after_max_attempts_and_skips_channel(harness, caplog):
    second_channel = make_channel("second-channel", "second")
    channels = [harness.channel, second_channel]
    fetch_results = [False] * delet.MAX_API_ATTEMPTS + [[]]
    harness.mocks.get_channels.return_value = channels
    harness.mocks.get_messages.side_effect = fetch_results

    harness.run()

    assert harness.mocks.get_messages.call_count == len(fetch_results)
    assert harness.mocks.check_access.call_count == len(channels)
    harness.mocks.delete_message.assert_not_called()
    assert "after 5 attempts, skipping channel" in caplog.text


def test_message_fetch_recovers_after_retry(harness):
    batches = [None, [make_message()], []]
    harness.mocks.get_messages.side_effect = batches

    harness.run()

    assert harness.mocks.get_messages.call_count == len(batches)
    harness.mocks.delete_message.assert_called_once()


def test_valid_resume_channel_skips_earlier_channels(harness):
    second_channel = make_channel("second-channel", "second")
    harness.mocks.get_channels.return_value = [harness.channel, second_channel]

    harness.run(args=["--resumechannel", "second-channel"])

    harness.mocks.check_access.assert_called_once()
    assert harness.mocks.check_access.call_args.args[0] == second_channel


def test_unknown_resume_channel_exits_before_processing(harness, caplog):
    with pytest.raises(SystemExit) as exc_info:
        harness.run(args=["--resumechannel", "missing-channel"])

    assert exc_info.value.code == 1
    harness.mocks.check_access.assert_not_called()
    harness.mocks.get_messages.assert_not_called()
    assert "Channel 'missing-channel' was not found" in caplog.text


@pytest.mark.parametrize("value", ["true", "false", 1, None])
def test_archival_enabled_rejects_non_boolean_values(value):
    with pytest.raises(SystemExit) as exc_info:
        delet.validate_config(
            make_config(archival_enabled=value),
            logging.getLogger(__name__),
        )

    assert exc_info.value.code == 1


def test_archival_enabled_requires_a_file():
    with pytest.raises(SystemExit) as exc_info:
        delet.validate_config(
            make_config(archival_enabled=True),
            logging.getLogger(__name__),
        )

    assert exc_info.value.code == 1


def test_example_config_is_valid():
    config_path = Path(delet.__file__).with_name("config.example.json")
    config = json.loads(config_path.read_text(encoding="utf-8"))

    delet.validate_config(config, logging.getLogger(__name__))
