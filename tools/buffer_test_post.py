"""Test post to X via Buffer (lib.buffer_api), outside the bsky_share_v3 run.

Builds the post the way bsky_share_v3 does (headline fitted to X_LIMIT, then " <url>")
and prints it. Nothing is posted without --yes.

    .venv/bin/python tools/buffer_test_post.py "Headline text" https://example.com/story
    .venv/bin/python tools/buffer_test_post.py "Headline text" https://example.com/story --yes
"""
from __future__ import annotations

import os
import sys

import click

import lib  # noqa: F401  (loads .env)
from lib.buffer_api import BufferError, BufferRateLimited, buffer_post
from lib.steps.bsky_share_v3 import X_LIMIT, x_text


@click.command()
@click.argument("headline")
@click.argument("url")
@click.option("--yes", is_flag=True, help="Actually publish. Without it, only prints the post.")
def cli(headline: str, url: str, yes: bool) -> None:
    api_key = os.environ.get("BUFFER_API_KEY")
    channel_id = os.environ.get("BUFFER_CHANNEL_ID")
    missing = [n for n, v in (("BUFFER_API_KEY", api_key), ("BUFFER_CHANNEL_ID", channel_id)) if not v]
    if missing:
        sys.exit(f"missing in .env: {', '.join(missing)}")

    text, cut = x_text({"final_headline": headline, "url": url})
    click.echo(f"--- post ({len(text) - len(url)} chars + URL counted as 23 by X"
               f"{'; headline CUT to fit ' + str(X_LIMIT) if cut else ''}) ---")
    click.echo(text)
    click.echo("---")
    if not yes:
        click.echo("dry run: add --yes to publish to X via Buffer")
        return
    try:
        post_id = buffer_post(text, api_key=api_key, channel_id=channel_id)
    except BufferRateLimited as e:
        sys.exit(f"rate limited (retry after {e.retry_after}s): {e}")
    except BufferError as e:
        sys.exit(str(e))
    click.echo(f"posted: Buffer post id {post_id}")


if __name__ == "__main__":
    cli()
