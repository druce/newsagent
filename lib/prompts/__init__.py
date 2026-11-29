"""Prompt registry — importing this package registers all prompts."""
from lib.prompts import filter_urls, extract_summaries  # noqa: F401
from lib.prompts import rate_quality, rate_on_topic, rate_importance  # noqa: F401
from lib.prompts import battle  # noqa: F401
from lib.prompts import name_topic  # noqa: F401
from lib.prompts import name_topic_batch  # noqa: F401
from lib.prompts import extract_noise_clusters  # noqa: F401
from lib.prompts import consolidate_cluster_names  # noqa: F401
from lib.prompts import assign_noise_batch  # noqa: F401  # registers `reassign_to_clusters`
from lib.prompts import write_section  # noqa: F401
from lib.prompts import critique_section  # noqa: F401
from lib.prompts import improve_section  # noqa: F401
from lib.prompts import critique_newsletter  # noqa: F401
from lib.prompts import improve_newsletter  # noqa: F401
from lib.prompts import generate_title  # noqa: F401
from lib.prompts import bsky_reorder  # noqa: F401
from lib.prompts import bsky_headlines  # noqa: F401
from lib.prompts import sitename  # noqa: F401
from lib.prompts import dedupe_vs_archive  # noqa: F401
from lib.prompts import coverage_boost  # noqa: F401
from lib.prompts import write_edition_section, edit_edition, merge_edition_cats  # noqa: F401
from lib.prompts import write_edition_draft_section, critique_edition_section, improve_edition_section  # noqa: F401
from lib.prompts import critique_edition_issue, improve_edition_issue  # noqa: F401

__all__ = [
    "filter_urls",
    "extract_summaries",
    "rate_quality",
    "rate_on_topic",
    "rate_importance",
    "battle",
    "name_topic",
    "name_topic_batch",
    "extract_noise_clusters",
    "consolidate_cluster_names",
    "assign_noise_batch",
    "write_section",
    "critique_section",
    "improve_section",
    "critique_newsletter",
    "improve_newsletter",
    "generate_title",
    "bsky_reorder",
    "bsky_headlines",
    "sitename",
    "dedupe_vs_archive",
    "coverage_boost",
    "write_edition_section",
    "edit_edition",
    "merge_edition_cats",
    "write_edition_draft_section",
    "critique_edition_section",
    "improve_edition_section",
    "critique_edition_issue",
    "improve_edition_issue",
]
