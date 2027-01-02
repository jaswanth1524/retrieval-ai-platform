"""Settings that do nothing as the others are, for the startup log and the doctor.

One table for both: each used to have its own few, so BACKUP_KEEP without BACKUP_DIR or
S3_PREFIX without S3_BUCKET was reported by neither.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from api.settings import AppSettings


class Unused(NamedTuple):
    setting: str
    message: str


# What must be set (any one of them) -> what does nothing without it. Paths of stores are
# left out: Compose sets them whether the store is on or not.
_NEEDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("raw_document_dir",),
        (
            "raw_document_versions",
            "auto_reindex_stale",
            "auto_rebuild_lost_index",
            "spreadsheet_calculations",
        ),
    ),
    (("url_ingest_enabled",), ("url_refresh_interval_minutes", "url_ingest_allow_private")),
    (
        ("backup_dir",),
        (
            "backup_interval_hours",
            "backup_keep",
            "backup_deleted_keep_days",
            "backup_drill_sample",
            "backup_copy_command",
        ),
    ),
    (("notify_url",), ("notify_events", "notify_format", "notify_allow_private")),
    (
        ("watch_dir", "watch_dirs"),
        ("watch_delete_missing", "watch_workspace", "watch_include", "watch_exclude"),
    ),
    (
        ("s3_bucket",),
        (
            "s3_endpoint",
            "s3_prefix",
            "s3_region",
            "s3_access_key_id",
            "s3_secret_access_key",
            "s3_delete_missing",
            "s3_workspace",
            "s3_include",
            "s3_exclude",
        ),
    ),
    (
        ("imap_host",),
        (
            "imap_user",
            "imap_password",
            "imap_folder",
            "imap_workspace",
            "imap_since_days",
            "imap_delete_missing",
        ),
    ),
    (("warmup_models",), ("warmup_in_background",)),
    (("otel_enabled",), ("otel_service_name", "otel_sample_ratio")),
    (("llm_fallback_provider",), ("llm_fallback_model",)),
    (("feedback_enabled",), ("feedback_retention_days",)),
    (("query_log_enabled",), ("query_log_retention_days",)),
    (("register_store_path",), ("register_documents_per_pass", "register_answers")),
    (("trace_enabled",), ("trace_leg_ranks",)),
    (("trusted_header_user",), ("trusted_header_level", "trusted_header_secret")),
)


def unused_settings(settings: AppSettings) -> list[Unused]:
    """Settings changed from their default that need another one that is off. By value,
    not by whether they were set: a copied ``.env.example`` sets every one."""

    fields = type(settings).model_fields
    found: list[Unused] = []
    for needed, dependents in _NEEDS:
        if any(getattr(settings, name) for name in needed):
            continue
        without = " or ".join(name.upper() for name in needed)
        for name in dependents:
            value = getattr(settings, name)
            if value == fields[name].default:
                continue
            # Numbers and switches only: the others can be secrets, commands or addresses.
            shown = f"={value}" if isinstance(value, int | float) else ""
            found.append(
                Unused(name.upper(), f"{name.upper()}{shown} has no effect without {without}.")
            )
    return found
