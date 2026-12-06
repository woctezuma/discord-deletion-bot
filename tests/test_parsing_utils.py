# ruff: noqa: S101
from src.parsing_utils import (
    message_parser_regex,
    message_parser_regexuser,
    message_parser_user,
)


def make_message(author_id="123", content="hello world"):
    return {
        "author": {"id": author_id},
        "content": content,
    }


class TestMessageParserUser:
    def test_matching_user_returns_id(self):
        msg = make_message(author_id="123")
        assert message_parser_user(msg, ["123"]) == "123"

    def test_non_matching_user_returns_false(self):
        msg = make_message(author_id="456")
        assert message_parser_user(msg, ["123"]) is False

    def test_empty_user_list(self):
        msg = make_message(author_id="123")
        assert message_parser_user(msg, []) is False


class TestMessageParserRegex:
    def test_match_found(self):
        msg = make_message(content="check https://example.com out")
        result = message_parser_regex(msg, r"https?://\S+")
        assert result == ["https://example.com"]

    def test_no_match(self):
        msg = make_message(content="nothing here")
        assert message_parser_regex(msg, r"https?://\S+") is False

    def test_case_insensitive(self):
        msg = make_message(content="HELLO WORLD")
        result = message_parser_regex(msg, r"hello")
        assert result == ["hello"]


class TestMessageParserRegexuser:
    def test_matching_user_and_regex(self):
        msg = make_message(author_id="123", content="spam link http://spam.com")
        result = message_parser_regexuser(msg, ["123"], r"http://\S+")
        assert result == ["http://spam.com"]

    def test_matching_user_no_regex(self):
        msg = make_message(author_id="123", content="no link here")
        assert message_parser_regexuser(msg, ["123"], r"http://\S+") is False

    def test_non_matching_user(self):
        msg = make_message(author_id="456", content="http://example.com")
        assert message_parser_regexuser(msg, ["123"], r"http://\S+") is False
