import argparse
import json
import logging
import sys
from pathlib import Path

from src.disk_utils import archive_message_csv
from src.parsing_utils import (
    message_parser_regex,
    message_parser_regexuser,
    message_parser_user,
)
from src.request_utils import (
    GUILD_FORUM_CHANNEL_TYPE,
    GUILD_TEXT_CHANNEL_TYPE,
    PRIVATE_THREAD_CHANNEL_TYPE,
    PUBLIC_THREAD_CHANNEL_TYPE,
    discordapi_check_channel_access,
    discordapi_delete_message,
    discordapi_get_channel_batch,
    discordapi_get_messages_batch,
    discordapi_get_thread_batch,
)

CONFIG_FNAME = "config.json"
MESSAGE_BATCH_SIZE = 100
MAX_API_ATTEMPTS = 5
ALLOWED_CHANNEL_TYPES = [
    GUILD_TEXT_CHANNEL_TYPE,
    PUBLIC_THREAD_CHANNEL_TYPE,
    PRIVATE_THREAD_CHANNEL_TYPE,
    GUILD_FORUM_CHANNEL_TYPE,
]
REQUIRED_CONFIG_KEYS = [
    "guild",
    "token",
    "mode",
    "ignore_channels",
    "archival_enabled",
]


def validate_config(cfg, logger):
    missing = [key for key in REQUIRED_CONFIG_KEYS if key not in cfg]
    if missing:
        logger.critical("Missing required config keys: %s", ", ".join(missing))
        sys.exit(1)
    if not isinstance(cfg["mode"], str) or cfg["mode"].lower() not in (
        "regex",
        "users",
        "regexuser",
    ):
        logger.critical(
            "Invalid mode: %r (must be 'regex', 'users', or 'regexuser')",
            cfg["mode"],
        )
        sys.exit(1)
    mode = cfg["mode"].lower()
    if mode in ("regex", "regexuser") and not cfg.get("match_regex"):
        logger.critical("Missing 'match_regex' required for the selected mode")
        sys.exit(1)
    if mode in ("users", "regexuser") and not cfg.get("match_users"):
        logger.critical("Missing 'match_users' required for the selected mode")
        sys.exit(1)
    if not isinstance(cfg["archival_enabled"], bool):
        logger.critical("Invalid 'archival_enabled': expected true or false")
        sys.exit(1)
    if cfg["archival_enabled"] and not cfg.get("archival_file"):
        logger.critical("Missing 'archival_file' required when archival is enabled")
        sys.exit(1)


def main():
    # start the logging module
    logging.basicConfig(format="%(levelname)s: %(message)s", level=logging.INFO)
    logger = logging.getLogger(__name__)

    # load the configuration file
    try:
        with Path(CONFIG_FNAME).open() as cfg_file:
            cfg = json.load(cfg_file)
    except FileNotFoundError as e:
        message = (
            f"Unable to start script (something with config.json is wrong?). Error:{e}"
        )
        logger.critical(message)
        sys.exit()

    validate_config(cfg, logger)

    # load in optional arguments to resume, to prevent re-iteration over millions of messages
    arg = argparse.ArgumentParser()
    arg.add_argument("-rf", "--resumefrom")
    arg.add_argument("-rc", "--resumechannel")
    arg.add_argument("-lb", "--lookback")
    arg.add_argument("-l", "--limit", type=int, default=0)
    arg.add_argument("-d", "--dryrun", action="store_true")
    args = vars(arg.parse_args())

    if args["dryrun"]:
        logger.warning(
            "DRY: Dry run mode enabled. Messages will not be deleted, but the bot will act like it is.",
        )

    # build the discord headers
    discord_headers = {"Authorization": "Bot " + cfg["token"]}

    # get all the server channels
    channels_raw = discordapi_get_channel_batch(cfg["guild"], discord_headers)

    if channels_raw is None:
        logger.critical(
            "Invalid Discord Guild! (check your token and bot permissions?)",
        )
        sys.exit()

    # get all the active threads
    threads_raw = discordapi_get_thread_batch(cfg["guild"], discord_headers)

    if threads_raw:
        channels_raw += threads_raw["threads"]

    # if the --resumechannel flag is set, lets skip to that channel
    if args["resumechannel"]:
        for i, channel in enumerate(channels_raw):
            if channel["id"] != str(args["resumechannel"]):
                message = f"RESUME: Skipping '{channel['id']}' (#{channel['name']}) on loop '{i}'"
                logger.info(message)
            else:
                message = f"RESUME: Resuming on '{channel['id']}' (#{channel['name']}) on loop '{i}'"
                logger.info(message)
                channels = channels_raw[i:]
                break
        else:
            logger.critical(
                "RESUME: Channel '%s' was not found in the guild",
                args["resumechannel"],
            )
            sys.exit(1)
    else:
        channels = channels_raw

    total_deleted = 0
    total_matched = 0

    # run through the channels, yes this is nested pretty badly don't @ me
    for channel in channels:
        if channel["type"] in ALLOWED_CHANNEL_TYPES:
            # if the channel is in the ignore list, skip
            if channel["id"] in cfg["ignore_channels"]:
                message = (
                    f"SKIPPING CHANNEL FROM CFG: {channel['id']} (#{channel['name']})"
                )
                logger.info(message)
                continue

            if discordapi_check_channel_access(channel, discord_headers):
                message = f"ALLOWED CHANNEL READ: {channel['id']} (#{channel['name']})"
                logger.info(message)

                if args["resumefrom"] and args["resumechannel"] == channel["id"]:
                    value_before = args["resumefrom"]
                else:
                    value_before = channel["last_message_id"]

                history = 0
                value_lastid = None
                fetch_attempts = 0

                while True:
                    message = "GETTING BATCH OF 100 MESSAGES: LAST ID {} in {}".format(
                        value_before,
                        channel["name"],
                    )
                    logger.info(message)
                    msgs = discordapi_get_messages_batch(
                        channel["id"],
                        value_before,
                        discord_headers,
                    )

                    # reloop if we dont get the right api data
                    if msgs is False or msgs is None:
                        fetch_attempts += 1
                        if fetch_attempts >= MAX_API_ATTEMPTS:
                            logger.error(
                                "FAILED to fetch messages for channel %s after %s attempts, skipping channel",
                                channel["id"],
                                fetch_attempts,
                            )
                            break
                        logger.warning(
                            "DISCORD API ERROR: Message batch unavailable, retrying (%s/%s)",
                            fetch_attempts,
                            MAX_API_ATTEMPTS,
                        )
                        continue

                    fetch_attempts = 0
                    history = history + len(msgs)

                    if history % 500 < MESSAGE_BATCH_SIZE:
                        logger.info(
                            "PROGRESS: %s messages scanned in #%s, %s deleted so far",
                            history,
                            channel["name"],
                            total_deleted,
                        )

                    for msg in msgs:
                        value_lastid = msg["id"]

                        if cfg["mode"].lower() == "users":
                            message_result = message_parser_user(
                                msg,
                                cfg["match_users"],
                            )
                        elif cfg["mode"].lower() == "regex":
                            message_result = message_parser_regex(
                                msg,
                                cfg["match_regex"],
                            )
                        elif cfg["mode"].lower() == "regexuser":
                            message_result = message_parser_regexuser(
                                msg,
                                cfg["match_users"],
                                cfg["match_regex"],
                            )
                        else:
                            logger.critical(
                                "Unsupported mode! (should be set to either users or regex)",
                            )
                            sys.exit(1)

                        # if this is returned to be true from the parsers, we have to act on the message
                        if message_result:
                            total_matched += 1
                            message = "MSG FOUND: Reason: {} Message: {}".format(
                                message_result,
                                msg["content"].lower(),
                            )
                            logger.info(message)

                            delete_succeeded = False
                            if args["dryrun"]:
                                logger.info(
                                    "DRY: Message matched but not deleted. --dryrun enabled!",
                                )
                            else:
                                for _ in range(MAX_API_ATTEMPTS):
                                    delete_succeeded = discordapi_delete_message(
                                        channel["id"],
                                        msg["id"],
                                        discord_headers,
                                    )
                                    if delete_succeeded:
                                        break
                                if not delete_succeeded:
                                    logger.error(
                                        "FAILED to delete message %s after %s attempts, skipping",
                                        msg["id"],
                                        MAX_API_ATTEMPTS,
                                    )

                            if delete_succeeded:
                                total_deleted += 1
                                if cfg["archival_enabled"]:
                                    archive_message_csv(
                                        channel,
                                        msg,
                                        cfg["archival_file"],
                                    )

                            limit_count = (
                                total_matched if args["dryrun"] else total_deleted
                            )
                            if args["limit"] and limit_count >= args["limit"]:
                                if args["dryrun"]:
                                    logger.warning(
                                        "LIMIT REACHED: %s messages matched during dry run, stopping",
                                        total_matched,
                                    )
                                else:
                                    logger.warning(
                                        "LIMIT REACHED: %s messages deleted, stopping",
                                        total_deleted,
                                    )
                                return

                    # if we are in limited lookback mode, hit n and move to next channel
                    if (
                        args["lookback"]
                        and args["lookback"] != 0
                        and history >= int(args["lookback"])
                    ):
                        message = f"LOOKBACK ENABLED, LOOPED THROUGH {history} MESSAGES IN {value_lastid}"
                        logger.info(message)
                        break

                    # if the value_lastid is not changing, we hit the end of the channel
                    if value_lastid is None or value_before == value_lastid:
                        message = f"END OF CHANNEL: LAST ID {value_lastid}"
                        logger.info(message)
                        break

                    value_before = value_lastid


if __name__ == "__main__":
    main()
