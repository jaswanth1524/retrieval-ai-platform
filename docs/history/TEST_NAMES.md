# Where the tests of each pass went

Until pass 54 a review pass put its tests in files named after itself
(`tests/test_pass21_answers.py`). They are now named by subject, and a file that held several
subjects was split. The notes in [PASSES.md](PASSES.md) and in older commits still use the old
names; look them up here. The test functions kept their names, so searching for one
(`git grep test_name`) finds it directly.

Helpers that other files imported from a pass's file are in `tests/helpers/`, under plain names.

## Backend

Paths are under `tests/`.

| Old file | Now in |
| --- | --- |
| `test_cli_pass11.py` | `test_cli_markdown.py`, `test_cli_profiles.py`, `test_eval_reports.py` |
| `test_parsers_pass12.py` | `test_image_ocr.py`, `test_json_and_code.py`, `test_opendocument.py`, `test_parser_faults.py` |
| `test_pass15_admin.py` | `test_backup_admin.py` |
| `test_pass15_answers.py` | `test_degraded_answers.py`, `test_follow_ups.py`, `test_query_log.py`, `test_summary_parts.py`, `test_trace_reports.py` |
| `test_pass15_ops.py` | `test_auto_reindex.py`, `test_fetch_limits.py`, `test_jobs.py`, `test_parse_isolation.py`, `test_raw_documents.py`, `test_restore.py`, `test_scheduled_backup.py`, `test_url_refresh.py` |
| `test_pass15_parsers.py` | `test_email_files.py`, `test_opendocument.py`, `test_text_formats.py` |
| `test_pass15_sources.py` | `test_archive_uploads.py`, `test_sitemap_imports.py`, `test_sitemap_listing.py`, `test_watched_folders.py` |
| `test_pass15_tuning.py` | `test_answer_cache_admin.py`, `test_eval_running_server.py`, `test_trace_reruns.py`, `test_workspace_settings.py` |
| `test_pass16_answers.py` | `test_degraded_answers.py`, `test_summary_parts.py`, `test_trace_reports.py` |
| `test_pass16_ingest.py` | `test_archive_uploads.py`, `test_backup_verify.py`, `test_opendocument.py`, `test_parse_warnings.py`, `test_sheet_layout.py`, `test_sitemap_imports.py`, `test_sitemap_listing.py`, `test_text_formats.py`, `test_url_refresh.py`, `test_watched_folders.py` |
| `test_pass16_tuning.py` | `test_eval_running_server.py`, `test_query_log.py`, `test_trace_reports.py`, `test_trace_reruns.py`, `test_what_if.py`, `test_workspace_settings.py` |
| `test_pass17_answers.py` | `test_answer_cache.py`, `test_client_disconnects.py`, `test_continue_answer.py`, `test_degraded_answers.py`, `test_follow_ups.py`, `test_numbers_in_citing_sentences.py`, `test_prompt_cache.py`, `test_prompt_fitting.py`, `test_question_slots.py`, `test_refusals.py`, `test_search_explain.py` |
| `test_pass17_eval.py` | `test_eval_answers.py`, `test_eval_dataset_drafts.py`, `test_eval_metrics.py`, `test_eval_model_runs.py`, `test_eval_sweep.py`, `test_trace_reports.py` |
| `test_pass17_ingest.py` | `test_audit_log.py`, `test_background_imports.py`, `test_backup_verify.py`, `test_cli_errors.py`, `test_csv_files.py`, `test_doctor.py`, `test_jobs.py`, `test_metrics_and_readiness.py`, `test_outline_and_preview.py`, `test_rate_limit_costs.py`, `test_restore.py`, `test_rtf_files.py`, `test_scheduled_backup.py`, `test_subtitles.py`, `test_url_document_names.py` |
| `test_pass18_answers.py` | `test_citation_markers.py`, `test_client_disconnects.py`, `test_continuation_joins.py`, `test_continue_answer.py`, `test_eval_answers.py`, `test_prompt_cache.py`, `test_prompt_fitting.py`, `test_search_explain.py`, `test_summary_parts.py` |
| `test_pass18_eval.py` | `test_eval_answers.py` |
| `test_pass18_formats.py` | `test_archive_from_url.py`, `test_text_formats.py` |
| `test_pass18_imports.py` | `test_import_spool.py` |
| `test_pass18_ingest.py` | `test_background_imports.py`, `test_deleted_workspace_backups.py`, `test_doctor.py`, `test_export.py`, `test_lost_index.py`, `test_parser_faults.py`, `test_restore.py`, `test_rtf_files.py`, `test_scheduled_backup.py`, `test_sitemap_listing.py`, `test_subtitles.py`, `test_url_document_names.py`, `test_zip_entry_limits.py` |
| `test_pass18_migrate.py` | `test_migrate.py` |
| `test_pass18_notify.py` | `test_notifications.py` |
| `test_pass18_numbers.py` | `test_numbers_in_citing_sentences.py` |
| `test_pass18_paths.py` | `test_names_with_folders.py` |
| `test_pass18_recovery.py` | `test_disk_room.py`, `test_doctor.py`, `test_document_details.py`, `test_document_listing.py`, `test_metrics_and_readiness.py`, `test_outline_and_preview.py`, `test_rebuild.py` |
| `test_pass20_answers.py` | `test_citation_markers.py`, `test_client_disconnects.py`, `test_continue_answer.py`, `test_eval_baselines.py`, `test_eval_dataset_drafts.py`, `test_question_slots.py`, `test_ragas_runner.py`, `test_refusals.py` |
| `test_pass20_features.py` | `test_backup_copies.py`, `test_lost_index.py`, `test_notifications.py`, `test_question_scope.py`, `test_url_document_names.py`, `test_verify_text.py`, `test_wrong_key_limit.py` |
| `test_pass20_ingest.py` | `test_disk_room.py`, `test_doctor.py`, `test_export.py`, `test_hidden_content.py`, `test_lost_index.py`, `test_migrate_in_background.py`, `test_raw_documents.py`, `test_reindex_races.py`, `test_restore.py`, `test_zip_entry_limits.py` |
| `test_pass21_answers.py` | `test_continuation_joins.py`, `test_continue_answer.py`, `test_relevance.py`, `test_shared_runs.py`, `test_verify_text.py` |
| `test_pass21_backups.py` | `test_backup_drill.py`, `test_migrate_in_background.py`, `test_restore.py` |
| `test_pass21_decomposition.py` | `test_query_decomposition.py` |
| `test_pass21_eval.py` | `test_eval_answers.py`, `test_eval_baselines.py` |
| `test_pass21_features.py` | `test_calibrate.py`, `test_duplicate_documents.py`, `test_question_batches.py`, `test_recheck_answers.py`, `test_self_check.py`, `test_sitemap_listing.py` |
| `test_pass21_hidden.py` | `test_hidden_content.py` |
| `test_pass21_ingest.py` | `test_archive_from_url.py`, `test_background_imports.py`, `test_migrate_in_background.py`, `test_zip_entry_limits.py` |
| `test_pass21_languages.py` | `test_refusals.py` |
| `test_pass21_mcp.py` | `test_mcp_documents.py` |
| `test_pass21_ops.py` | `test_backup_copies.py`, `test_lost_index.py` |
| `test_pass22_answers.py` | `test_continue_answer.py`, `test_recheck_answers.py`, `test_self_check.py`, `test_shared_runs.py` |
| `test_pass22_eval.py` | `test_eval_answers.py`, `test_eval_metrics.py`, `test_eval_model_runs.py` |
| `test_pass22_features.py` | `test_background_batches.py` |
| `test_pass22_hidden.py` | `test_hidden_table_and_style_content.py` |
| `test_pass22_mcp.py` | `test_mcp_documents.py` |
| `test_pass22_ops.py` | `test_backup_drill.py`, `test_backup_verify.py`, `test_duplicate_documents.py`, `test_export.py`, `test_import_spool.py`, `test_migrate.py`, `test_rate_limit_costs.py`, `test_restore.py` |
| `test_pass22_verify.py` | `test_chinese_and_japanese_checks.py`, `test_self_check.py` |
| `test_pass23_answers.py` | `test_background_batches.py`, `test_chinese_and_japanese_checks.py`, `test_continue_answer.py`, `test_passage_reads.py`, `test_recheck_answers.py` |
| `test_pass23_citations.py` | `test_full_width_citations.py` |
| `test_pass23_continue.py` | `test_continuation_joins.py` |
| `test_pass23_ops.py` | `test_backup_drill.py`, `test_backup_verify.py`, `test_eval_baselines.py`, `test_eval_metrics.py`, `test_hidden_table_and_style_content.py`, `test_migrate.py`, `test_migrate_in_background.py`, `test_restore.py` |
| `test_pass23_selfcheck.py` | `test_continue_command.py`, `test_self_check.py` |
| `test_pass24_answers.py` | `test_relevance.py`, `test_self_check_by_meaning.py` |
| `test_pass24_keys.py` | `test_api_keys_file.py` |
| `test_pass24_parsers.py` | `test_office_contents.py`, `test_pdf_tables.py`, `test_sheet_layout.py` |
| `test_pass24_replay.py` | `test_eval_replay.py` |
| `test_pass24_shares.py` | `test_shares.py` |
| `test_pass25_cjk.py` | `test_chinese_and_japanese_checks.py` |
| `test_pass25_decomposition.py` | `test_query_decomposition.py` |
| `test_pass25_fallback.py` | `test_llm_fallback.py` |
| `test_pass25_lock.py` | `test_process_lock.py` |
| `test_pass25_security.py` | `test_backup_copies.py`, `test_key_checks.py`, `test_mcp_documents.py`, `test_notifications.py`, `test_secrets_and_private_files.py` |
| `test_pass25_shares.py` | `test_shares.py` |
| `test_pass25_traces.py` | `test_trace_access.py` |
| `test_pass26_answers.py` | `test_answer_options.py` |
| `test_pass26_cli.py` | `test_shares_and_traces_for_clients.py` |
| `test_pass26_eval.py` | `test_baseline_guard.py` |
| `test_pass26_fixes.py` | `test_continue_answer.py`, `test_continue_command.py`, `test_llm_fallback.py` |
| `test_pass26_ops.py` | `test_api_keys_file.py`, `test_audit_log.py`, `test_doctor.py`, `test_metrics_and_readiness.py`, `test_migrate_shares_and_audit.py`, `test_parser_faults.py`, `test_rate_limit_costs.py` |
| `test_pass26_perf.py` | `test_local_model_queue.py`, `test_question_scope.py` |
| `test_pass27_fixes.py` | `test_archive_from_url.py`, `test_client_disconnects.py`, `test_continuation_joins.py`, `test_continue_answer.py`, `test_import_spool.py`, `test_mcp_errors.py` |
| `test_pass28_backend.py` | `test_answers_across_workspaces.py`, `test_background_batches.py`, `test_client_disconnects.py`, `test_document_listing.py`, `test_half_indexed_documents.py`, `test_import_spool.py`, `test_uploads_that_never_replace.py` |
| `test_pass28_docker.py` | `test_docker_deploy.py` |
| `test_pass28_formats.py` | `test_office_contents.py`, `test_outlook_messages.py` |
| `test_pass28_mcp.py` | `test_mcp_add_file.py`, `test_notifications.py`, `test_shares_and_traces_for_clients.py` |
| `test_pass28_span.py` | `test_answers_across_workspaces.py` |
| `test_pass29_perf.py` | `test_eval_bench.py`, `test_ingest_batches.py`, `test_model_loading.py`, `test_shares.py`, `test_vectors_on_disk.py` |
| `test_pass30_retrieval.py` | `test_archived_documents.py`, `test_dense_blend.py`, `test_eval_bench.py`, `test_eval_corpora.py` |
| `routes_http/test_http_pass30_warming.py` | `routes_http/test_http_warming.py` |
| `test_pass31_admin_cli.py` | `test_cli_admin_commands.py` |
| `test_pass31_archived.py` | `test_archived_documents.py`, `test_refusals.py` |
| `test_pass31_migrate.py` | `test_migrate_snapshots.py` |
| `test_pass31_parse_child.py` | `test_parse_child.py` |
| `test_pass31_rebuild.py` | `test_rebuild.py` |
| `test_pass32_coverage.py` | `test_answer_cache_fields.py`, `test_email_files.py`, `test_eval_baselines.py`, `test_migrate_snapshots.py`, `test_model_files.py` |
| `test_pass32_zip_guard.py` | `test_zip_entry_limits.py` |
| `test_pass33_backend.py` | `test_background_imports.py`, `test_index_change_log.py`, `test_mcp_add_file.py`, `test_notifications.py`, `test_passage_reads.py`, `test_query_log.py`, `test_rate_limit_costs.py`, `test_search_client_leaves.py`, `test_sitemap_imports.py` |
| `test_pass34_backend.py` | `test_index_change_log.py`, `test_migrate_snapshots.py`, `test_passage_reads.py`, `test_sitemap_import_cancelling.py`, `test_watched_folders.py`, `test_what_if.py` |
| `test_pass34_clients.py` | `test_shares_and_traces_for_clients.py` |
| `test_pass34_security.py` | `test_backup_copies.py`, `test_cli_profiles.py`, `test_deleted_workspace_backups.py`, `test_key_checks.py`, `test_mcp_add_file.py`, `test_parser_faults.py`, `test_secrets_and_private_files.py`, `test_zip_entry_limits.py` |
| `test_pass35_backend.py` | `test_continue_answer.py`, `test_email_files.py`, `test_jobs.py`, `test_migrate.py`, `test_migrate_in_background.py`, `test_question_batches.py`, `test_scheduled_backup.py`, `test_sitemap_import_cancelling.py`, `test_summary_parts.py`, `test_watched_folders.py`, `test_what_if.py`, `test_workspace_settings.py` |
| `test_pass35_security.py` | `test_audit_log.py`, `test_cli_profiles.py`, `test_cross_site_guard.py`, `test_fetch_limits.py`, `test_mcp_add_file.py`, `test_secrets_and_private_files.py` |
| `test_pass36_backend.py` | `test_background_imports.py`, `test_deleted_workspace_backups.py`, `test_jobs.py`, `test_lost_index.py`, `test_migrate.py`, `test_outline_and_preview.py`, `test_rebuild.py`, `test_reindex_races.py` |
| `test_pass36_security.py` | `test_audit_log.py`, `test_cli_profiles.py`, `test_cross_site_guard.py`, `test_mcp_add_file.py`, `test_notifications.py`, `test_parser_faults.py`, `test_trace_access.py`, `test_watched_folders.py` |
| `test_pass37_fixes.py` | `test_url_refresh.py`, `test_wrong_key_limit.py` |
| `test_pass37_low_fixes.py` | `test_api_keys_file.py`, `test_backup_verify.py`, `test_cli_output.py`, `test_eval_model_runs.py`, `test_key_checks.py`, `test_mcp_url_tools.py`, `test_metrics_and_readiness.py`, `test_rate_limit_costs.py`, `test_reindex_races.py`, `test_shares.py`, `test_sitemap_listing.py`, `test_sqlite_store.py`, `test_streaming.py`, `test_url_refresh.py` |
| `test_pass38_fixes.py` | `test_answer_cache_admin.py`, `test_answers_across_workspaces.py`, `test_cli_profiles.py`, `test_cross_site_guard.py`, `test_doctor.py`, `test_key_checks.py`, `test_lost_workspaces.py`, `test_mcp_url_tools.py`, `test_notifications.py`, `test_question_batches.py`, `test_rebuild.py`, `test_scheduled_backup.py`, `test_url_paths.py`, `test_what_if.py`, `test_wrong_key_limit.py` |
| `test_pass39_fixes.py` | `test_audit_log.py`, `test_static_files.py` |
| `test_pass40_fixes.py` | `test_cli_errors.py`, `test_disk_room.py`, `test_document_details.py`, `test_fetch_limits.py`, `test_sitemap_imports.py`, `test_sitemap_listing.py`, `test_url_document_names.py`, `test_url_refresh.py` |
| `test_pass41_fixes.py` | `test_ingest_batches.py`, `test_ragas_runner.py`, `test_refusals.py`, `test_self_check.py`, `test_sitemap_listing.py`, `test_url_refresh.py` |
| `test_pass42_extraction.py` | `test_extraction.py` |
| `test_pass42_fixes.py` | `test_parse_warnings.py`, `test_rerank_passage_window.py`, `test_second_search.py` |
| `test_pass42_mcp_http.py` | `test_mcp_http.py` |
| `test_pass42_otel.py` | `test_otel.py` |
| `test_pass42_proxy_signin.py` | `test_background_batches.py`, `test_proxy_signin.py` |
| `test_pass42_s3.py` | `test_s3_bucket.py` |
| `test_pass42_version_text.py` | `test_version_text.py` |
| `test_pass43_fixes.py` | `test_docker_deploy.py`, `test_extraction.py`, `test_extraction_replies.py`, `test_image_ocr.py`, `test_otel.py`, `test_s3_bucket.py` |
| `test_pass44_fixes.py` | `test_extraction_replies.py`, `test_mcp_extraction.py` |
| `test_pass44_multi_hop.py` | `test_multi_hop.py` |
| `test_pass45_fixes.py` | `test_backup_copies.py`, `test_extraction_long_documents.py`, `test_extraction_replies.py`, `test_mcp_extraction.py`, `test_s3_bucket.py` |
| `test_pass45_parsers.py` | `test_email_files.py`, `test_json_and_code.py`, `test_office_contents.py`, `test_opendocument.py`, `test_parser_faults.py`, `test_rtf_files.py`, `test_sitemap_listing.py`, `test_xml_files.py` |
| `test_pass45_sync_zips.py` | `test_backup_verify.py`, `test_cli_errors.py`, `test_parser_faults.py`, `test_sync_command.py`, `test_zip_entry_limits.py` |
| `test_pass46_admin.py` | `test_backup_drill.py`, `test_doctor.py`, `test_import_spool.py`, `test_migrate.py`, `test_migrate_in_background.py`, `test_scheduled_backup.py` |
| `test_pass46_answers.py` | `test_answers_across_workspaces.py`, `test_chinese_and_japanese_checks.py`, `test_citation_markers.py`, `test_cli_markdown.py`, `test_continuation_joins.py`, `test_continue_answer.py`, `test_follow_ups.py`, `test_numbers_in_citing_sentences.py`, `test_recheck_answers.py`, `test_refusals.py` |
| `test_pass46_chat_completions.py` | `test_chat_completions.py` |
| `test_pass46_cli.py` | `test_cli_errors.py`, `test_cli_file_names.py`, `test_cli_output.py`, `test_cli_question_files.py`, `test_shares_and_traces_for_clients.py` |
| `test_pass46_eval.py` | `test_eval_baselines.py`, `test_eval_replay.py`, `test_eval_reports.py`, `test_extraction_eval.py`, `test_ragas_runner.py` |
| `test_pass46_imports.py` | `test_background_imports.py`, `test_import_spool.py`, `test_url_document_names.py` |
| `test_pass46_languages.py` | `test_answers_in_another_language.py` |
| `test_pass46_parsers.py` | `test_csv_files.py`, `test_email_files.py`, `test_image_ocr.py`, `test_office_contents.py`, `test_opendocument.py`, `test_pdf_tables.py`, `test_rtf_files.py`, `test_subtitles.py`, `test_xml_files.py` |
| `test_pass46_storage.py` | `test_document_listing.py` |
| `test_pass47_answers.py` | `test_continue_answer.py`, `test_follow_ups.py`, `test_llm_local.py`, `test_passage_reads.py`, `test_second_search.py`, `test_streaming.py` |
| `test_pass47_checks.py` | `test_answer_check_reading.py` |
| `test_pass47_data_loss.py` | `test_cli_errors.py`, `test_eval_running_server.py`, `test_half_indexed_documents.py`, `test_import_spool.py`, `test_migrate.py`, `test_scheduled_backup.py`, `test_sync_command.py` |
| `test_pass47_ops.py` | `test_backup_verify.py`, `test_cli_errors.py`, `test_cli_file_names.py`, `test_document_listing.py`, `test_eval_running_server.py`, `test_file_names_by_case.py`, `test_jobs.py`, `test_mcp_errors.py`, `test_notifications.py`, `test_rebuild.py`, `test_watched_folders.py`, `test_workspace_settings.py` |
| `test_pass47_parsers.py` | `test_archive_uploads.py`, `test_email_files.py`, `test_fetch_limits.py`, `test_html_contents.py`, `test_office_contents.py`, `test_pdf_forms.py`, `test_subtitles.py`, `test_tokenizer_limits.py` |
| `test_pass48.py` | `test_file_names_by_case.py`, `test_html_contents.py`, `test_mcp_errors.py`, `test_prompt_fitting.py`, `test_summary_parts.py` |
| `test_pass49_attachments.py` | `test_email_attachments.py` |
| `test_pass49_calculations.py` | `test_spreadsheet_calculations.py` |
| `test_pass49_chats.py` | `test_chat_history.py` |
| `test_pass49_cli_calculate.py` | `test_cli_calculate.py` |
| `test_pass49_glossary.py` | `test_glossary.py` |
| `test_pass49_parsers.py` | `test_csv_files.py`, `test_office_contents.py`, `test_sheet_titles_and_numbers.py`, `test_word_numbering.py`, `test_xml_files.py` |
| `test_pass49_question_calculations.py` | `test_question_calculations.py` |
| `test_pass50_bug_hunt.py` | `test_api_keys_file.py`, `test_citation_markers.py`, `test_csv_files.py`, `test_email_attachments.py`, `test_glossary.py`, `test_half_characters.py`, `test_parser_faults.py`, `test_question_calculations.py`, `test_rtf_files.py`, `test_s3_bucket.py`, `test_table_headers.py`, `test_table_totals.py`, `test_url_paths.py`, `test_word_numbering.py`, `test_xml_files.py` |
| `test_pass50_small_models.py` | `test_rows_and_counts_for_small_models.py` |
| `test_pass51_calculations.py` | `test_calculated_figures.py` |
| `routes_http/test_http_pass51.py` | `routes_http/test_http_upload_places.py` |
| `test_pass52_bug_hunt.py` | `test_text_encodings.py` |
| `test_pass53_bug_hunt.py` | `test_archived_documents.py`, `test_cli_markdown.py`, `test_extraction_replies.py`, `test_figures_written_another_way.py`, `test_sheet_titles_and_numbers.py`, `test_sitemap_listing.py` |

## Frontend

Paths are under `frontend/tests/`.

| Old file | Now in |
| --- | --- |
