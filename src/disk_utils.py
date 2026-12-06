import csv
from pathlib import Path

CSV_HEADER = [
    "timestamp",
    "channel_id",
    "channel_name",
    "message_id",
    "author_id",
    "author_username",
    "content",
]


def archive_message_csv(channel, message, file) -> bool:
    file_path = Path(file)
    write_header = not file_path.exists() or file_path.stat().st_size == 0
    with file_path.open("a", encoding="utf-8", newline="") as f:
        f_writer = csv.writer(f)
        if write_header:
            f_writer.writerow(CSV_HEADER)
        f_writer.writerow(
            [
                message["timestamp"],
                channel["id"],
                channel["name"],
                message["id"],
                message["author"]["id"],
                message["author"]["username"],
                message["content"],
            ],
        )
    return True
