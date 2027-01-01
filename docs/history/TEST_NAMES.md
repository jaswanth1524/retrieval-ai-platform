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
| `frontend/tests/api/pass26Upload.test.ts` | `frontend/tests/api/uploads.test.ts` |
| `frontend/tests/components/pass7.test.tsx` | `frontend/tests/components/DocumentCard.test.tsx`, `frontend/tests/components/FeedbackPanel.test.tsx`, `frontend/tests/components/ServerActivity.test.tsx`, `frontend/tests/components/ServerNotices.test.tsx`, `frontend/tests/components/SummaryDialog.test.tsx`, `frontend/tests/components/TracesPanel.test.tsx`, `frontend/tests/components/inspectorTabs.test.tsx`, `frontend/tests/components/threadScroll.test.tsx`, `frontend/tests/components/unfinishedAnswers.test.tsx`, `frontend/tests/components/weakSupport.test.tsx`, `frontend/tests/hooks/useCorpusAutoRefresh.test.ts` |
| `frontend/tests/components/pass9.test.tsx` | `frontend/tests/components/ServerActivity.test.tsx`, `frontend/tests/components/autoCitedAnswer.test.tsx`, `frontend/tests/components/notFoundAnswer.test.tsx`, `frontend/tests/components/threadAnnouncements.test.tsx`, `frontend/tests/components/waitingForModel.test.tsx`, `frontend/tests/utils/appHelpers.test.ts` |
| `frontend/tests/components/pass11.test.tsx` | `frontend/tests/components/SearchPanel.test.tsx`, `frontend/tests/components/ServerNotices.test.tsx`, `frontend/tests/components/TracesPanel.test.tsx`, `frontend/tests/components/UnansweredPanel.test.tsx`, `frontend/tests/components/VersionHistory.test.tsx`, `frontend/tests/components/answerSettings.test.tsx`, `frontend/tests/components/composerScope.test.tsx` |
| `frontend/tests/components/pass12.test.tsx` | `frontend/tests/components/CitationCard.test.tsx`, `frontend/tests/components/SearchPanel.test.tsx`, `frontend/tests/components/ServerActivity.test.tsx`, `frontend/tests/components/ServerNotices.test.tsx`, `frontend/tests/components/composerScope.test.tsx`, `frontend/tests/components/inspectorTabs.test.tsx`, `frontend/tests/components/savedAnswers.test.tsx`, `frontend/tests/components/viewerPassages.test.tsx` |
| `frontend/tests/components/pass13.test.tsx` | `frontend/tests/components/DocumentCard.test.tsx`, `frontend/tests/components/FilePreview.test.tsx`, `frontend/tests/components/SearchPanel.test.tsx`, `frontend/tests/components/ServerActivity.test.tsx`, `frontend/tests/components/TracesPanel.test.tsx`, `frontend/tests/components/answerSettings.test.tsx`, `frontend/tests/components/savedAnswers.test.tsx` |
| `frontend/tests/components/pass14.test.tsx` | `frontend/tests/components/answerNotes.test.tsx`, `frontend/tests/components/savedAnswers.test.tsx`, `frontend/tests/components/threadAnnouncements.test.tsx`, `frontend/tests/hooks/useDialog.test.tsx`, `frontend/tests/utils/clipboard.test.ts` |
| `frontend/tests/components/pass15.test.tsx` | `frontend/tests/components/CitationCard.test.tsx`, `frontend/tests/components/ConversationList.test.tsx`, `frontend/tests/components/answerNotes.test.tsx`, `frontend/tests/components/askingAgain.test.tsx`, `frontend/tests/hooks/unchangedListing.test.ts` |
| `frontend/tests/components/pass15Features.test.tsx` | `frontend/tests/components/ConversationList.test.tsx`, `frontend/tests/components/DocumentCard.test.tsx`, `frontend/tests/components/ReviewPanel.test.tsx`, `frontend/tests/components/SummaryDialog.test.tsx`, `frontend/tests/components/ToastRow.test.tsx`, `frontend/tests/components/answerVersions.test.tsx` |
| `frontend/tests/components/pass17.test.tsx` | `frontend/tests/components/ReviewPanel.test.tsx`, `frontend/tests/components/answerVersions.test.tsx`, `frontend/tests/components/recentlyDeleted.test.tsx`, `frontend/tests/components/savedRecheck.test.tsx`, `frontend/tests/components/scoreReport.test.tsx`, `frontend/tests/components/unfinishedAnswers.test.tsx`, `frontend/tests/components/viewerOutline.test.tsx`, `frontend/tests/components/viewerPassages.test.tsx`, `frontend/tests/hooks/storedConversations.test.ts` |
| `frontend/tests/components/pass18.test.tsx` | `frontend/tests/components/composerText.test.tsx`, `frontend/tests/components/recentlyDeleted.test.tsx`, `frontend/tests/components/savedRecheck.test.tsx`, `frontend/tests/utils/searchHistory.test.ts`, `frontend/tests/utils/usage.test.ts` |
| `frontend/tests/components/pass18Collected.test.tsx` | `frontend/tests/components/collected.test.tsx` |
| `frontend/tests/components/pass18Remaining.test.tsx` | `frontend/tests/components/ConversationList.test.tsx`, `frontend/tests/components/FilePreview.test.tsx`, `frontend/tests/components/answerVersions.test.tsx`, `frontend/tests/components/backups.test.tsx`, `frontend/tests/components/savedAnswers.test.tsx`, `frontend/tests/components/whyThisAnswer.test.tsx` |
| `frontend/tests/components/pass18Ui.test.tsx` | `frontend/tests/components/ChatHeader.test.tsx`, `frontend/tests/components/adminTools.test.tsx`, `frontend/tests/components/answerNotes.test.tsx`, `frontend/tests/components/savedAnswers.test.tsx`, `frontend/tests/utils/readingMemory.test.ts` |
| `frontend/tests/components/pass20Composer.test.tsx` | `frontend/tests/components/composerScope.test.tsx`, `frontend/tests/components/composerText.test.tsx`, `frontend/tests/components/unfinishedAnswers.test.tsx` |
| `frontend/tests/components/pass21Bulk.test.tsx` | `frontend/tests/components/selectConversations.test.tsx` |
| `frontend/tests/components/pass21Calibrate.test.tsx` | `frontend/tests/components/scoreReport.test.tsx` |
| `frontend/tests/components/pass21Card.test.tsx` | `frontend/tests/components/DocumentCard.test.tsx` |
| `frontend/tests/components/pass21Composer.test.tsx` | `frontend/tests/components/composerScope.test.tsx`, `frontend/tests/components/composerText.test.tsx` |
| `frontend/tests/components/pass21Recheck.test.tsx` | `frontend/tests/components/savedRecheck.test.tsx` |
| `frontend/tests/components/pass21SelfCheck.test.tsx` | `frontend/tests/components/selfCheck.test.tsx` |
| `frontend/tests/components/pass21Templates.test.tsx` | `frontend/tests/components/questionTemplates.test.tsx` |
| `frontend/tests/components/pass22Fixes.test.tsx` | `frontend/tests/components/savedRecheck.test.tsx`, `frontend/tests/components/selectConversations.test.tsx`, `frontend/tests/components/selfCheck.test.tsx`, `frontend/tests/hooks/useViewerTrail.test.ts` |
| `frontend/tests/components/pass23Fixes.test.tsx` | `frontend/tests/components/composerText.test.tsx`, `frontend/tests/components/savedRecheck.test.tsx`, `frontend/tests/components/selectConversations.test.tsx`, `frontend/tests/components/viewerPassages.test.tsx` |
| `frontend/tests/components/pass24Shares.test.tsx` | `frontend/tests/components/shares.test.tsx` |
| `frontend/tests/components/pass24Workspaces.test.tsx` | `frontend/tests/components/WorkspaceBar.test.tsx` |
| `frontend/tests/components/pass26Continue.test.tsx` | `frontend/tests/components/unfinishedAnswers.test.tsx` |
| `frontend/tests/components/pass26CorpusOrder.test.tsx` | `frontend/tests/components/longLists.test.tsx` |
| `frontend/tests/components/pass27Chat.test.tsx` | `frontend/tests/components/IconRail.test.tsx`, `frontend/tests/components/streamingAnswer.test.tsx`, `frontend/tests/components/threadAnnouncements.test.tsx` |
| `frontend/tests/components/pass27Retry.test.ts` | `frontend/tests/hooks/retryRestore.test.ts` |
| `frontend/tests/components/pass28Features.test.tsx` | `frontend/tests/components/BatchDialog.test.tsx`, `frontend/tests/components/UrlIngestForm.test.tsx`, `frontend/tests/components/VerifyDialog.test.tsx`, `frontend/tests/components/backups.test.tsx`, `frontend/tests/hooks/useCommands.test.ts`, `frontend/tests/utils/folderFiles.test.ts` |
| `frontend/tests/components/pass28Fixes.test.tsx` | `frontend/tests/components/FeedbackPanel.test.tsx`, `frontend/tests/components/ToastRow.test.tsx`, `frontend/tests/components/TracesPanel.test.tsx`, `frontend/tests/components/adminTools.test.tsx`, `frontend/tests/components/backups.test.tsx`, `frontend/tests/components/moveServer.test.tsx`, `frontend/tests/hooks/appHooks.test.tsx` |
| `frontend/tests/components/pass28Span.test.tsx` | `frontend/tests/components/otherWorkspaces.test.tsx`, `frontend/tests/hooks/unchangedListing.test.ts` |
| `frontend/tests/components/pass30Warming.test.tsx` | `frontend/tests/components/ServerNotices.test.tsx`, `frontend/tests/components/otherTabAnswer.test.tsx` |
| `frontend/tests/components/pass31OtherTab.test.tsx` | `frontend/tests/components/SearchPanel.test.tsx`, `frontend/tests/components/otherTabAnswer.test.tsx` |
| `frontend/tests/components/pass33Fixes.test.tsx` | `frontend/tests/api/requestErrors.test.ts`, `frontend/tests/api/sse.test.ts`, `frontend/tests/components/collected.test.tsx`, `frontend/tests/components/originalPreview.test.tsx` |
| `frontend/tests/components/pass33Inert.test.tsx` | `frontend/tests/hooks/useDialog.test.tsx` |
| `frontend/tests/components/pass33LiveText.test.tsx` | `frontend/tests/components/streamingAnswer.test.tsx` |
| `frontend/tests/components/pass33Viewer.test.tsx` | `frontend/tests/components/viewerWorkspace.test.tsx` |
| `frontend/tests/components/pass34Fixes.test.tsx` | `frontend/tests/components/BatchDialog.test.tsx`, `frontend/tests/components/VerifyDialog.test.tsx`, `frontend/tests/components/originalPreview.test.tsx`, `frontend/tests/components/viewerOutline.test.tsx`, `frontend/tests/hooks/usePanelList.test.ts`, `frontend/tests/utils/readingMemory.test.ts` |
| `frontend/tests/components/pass35Fixes.test.tsx` | `frontend/tests/components/BatchDialog.test.tsx`, `frontend/tests/components/CommandPalette.test.tsx`, `frontend/tests/hooks/workspaceAccess.test.ts`, `frontend/tests/utils/pool.test.ts` |
| `frontend/tests/components/pass36Fixes.test.tsx` | `frontend/tests/api/requestErrors.test.ts`, `frontend/tests/components/VerifyDialog.test.tsx`, `frontend/tests/hooks/useCommands.test.ts`, `frontend/tests/utils/stateLabels.test.ts` |
| `frontend/tests/components/pass37Fixes.test.tsx` | `frontend/tests/components/ChatHeader.test.tsx`, `frontend/tests/components/shares.test.tsx`, `frontend/tests/hooks/traceCache.test.ts` |
| `frontend/tests/components/pass37LowFixes.test.tsx` | `frontend/tests/api/sse.test.ts`, `frontend/tests/hooks/streamHandlers.test.ts`, `frontend/tests/hooks/traceCache.test.ts`, `frontend/tests/hooks/usePanelList.test.ts` |
| `frontend/tests/components/pass38Fixes.test.tsx` | `frontend/tests/components/otherWorkspaces.test.tsx`, `frontend/tests/hooks/traceCache.test.ts`, `frontend/tests/hooks/useDialog.test.tsx`, `frontend/tests/hooks/useLinks.test.ts`, `frontend/tests/utils/stateLabels.test.ts` |
| `frontend/tests/components/pass39Thread.test.tsx` | `frontend/tests/components/threadScroll.test.tsx` |
| `frontend/tests/components/pass40Fixes.test.tsx` | `frontend/tests/components/askingAgain.test.tsx`, `frontend/tests/components/longLists.test.tsx` |
| `frontend/tests/components/pass42Extraction.test.tsx` | `frontend/tests/components/ExtractionDialog.test.tsx` |
| `frontend/tests/components/pass42Features.test.tsx` | `frontend/tests/components/VersionHistory.test.tsx`, `frontend/tests/components/duplicateCopies.test.tsx` |
| `frontend/tests/components/pass42PdfQuote.test.tsx` | `frontend/tests/components/PdfQuotePane.test.tsx` |
| `frontend/tests/components/pass42ViewerFallback.test.tsx` | `frontend/tests/components/quotePaneFallback.test.tsx` |
| `frontend/tests/components/pass42ViewerTarget.test.tsx` | `frontend/tests/components/quotePaneTarget.test.tsx` |
| `frontend/tests/components/pass43Extraction.test.tsx` | `frontend/tests/components/ExtractionDialog.test.tsx` |
| `frontend/tests/components/pass43PdfLoad.test.tsx` | `frontend/tests/components/pdfLoadRetry.test.tsx` |
| `frontend/tests/components/pass46Fixes.test.tsx` | `frontend/tests/components/BatchDialog.test.tsx`, `frontend/tests/components/SearchPanel.test.tsx`, `frontend/tests/components/ServerActivity.test.tsx`, `frontend/tests/components/TracesPanel.test.tsx`, `frontend/tests/components/backups.test.tsx`, `frontend/tests/components/collected.test.tsx`, `frontend/tests/components/composerText.test.tsx`, `frontend/tests/components/dialogJobs.test.tsx`, `frontend/tests/components/savedRecheck.test.tsx`, `frontend/tests/components/selectConversations.test.tsx`, `frontend/tests/components/threadScroll.test.tsx`, `frontend/tests/components/whyThisAnswer.test.tsx` |
| `frontend/tests/components/pass46Focus.test.tsx` | `frontend/tests/components/cancelledDelete.test.tsx`, `frontend/tests/components/savedAnswers.test.tsx` |
| `frontend/tests/components/pass47Fixes.test.tsx` | `frontend/tests/components/CitationCard.test.tsx`, `frontend/tests/components/ConfirmInline.test.tsx`, `frontend/tests/components/ServerActivity.test.tsx`, `frontend/tests/components/VerifyDialog.test.tsx`, `frontend/tests/components/backups.test.tsx`, `frontend/tests/components/composerText.test.tsx`, `frontend/tests/components/dialogJobs.test.tsx`, `frontend/tests/components/shares.test.tsx`, `frontend/tests/components/unfinishedAnswers.test.tsx`, `frontend/tests/components/viewerPassages.test.tsx` |
| `frontend/tests/components/pass47Pdf.test.tsx` | `frontend/tests/components/pdfSecondQuote.test.tsx` |
| `frontend/tests/components/pass49Calculation.test.tsx` | `frontend/tests/components/calculatedAnswer.test.tsx` |
| `frontend/tests/hooks/pass14.test.ts` | `frontend/tests/hooks/askScope.test.ts`, `frontend/tests/hooks/importConversations.test.ts` |
| `frontend/tests/hooks/pass14Store.test.ts` | `frontend/tests/hooks/listingBeforeHistory.test.ts` |
| `frontend/tests/hooks/pass18Continue.test.ts` | `frontend/tests/hooks/continueAnswer.test.ts` |
| `frontend/tests/hooks/pass18Trash.test.ts` | `frontend/tests/hooks/trashedConversations.test.ts` |
| `frontend/tests/hooks/pass20Continue.test.ts` | `frontend/tests/hooks/continueAnswer.test.ts`, `frontend/tests/hooks/regenerate.test.ts` |
| `frontend/tests/hooks/pass21Continue.test.ts` | `frontend/tests/hooks/continueAnswer.test.ts` |
| `frontend/tests/hooks/pass21LeaveGuard.test.ts` | `frontend/tests/hooks/useLeaveGuard.test.ts` |
| `frontend/tests/hooks/pass21Links.test.ts` | `frontend/tests/hooks/useLinks.test.ts` |
| `frontend/tests/hooks/pass21Store.test.ts` | `frontend/tests/hooks/chatStoreTabs.test.ts` |
| `frontend/tests/hooks/pass21ViewerTrail.test.ts` | `frontend/tests/hooks/useViewerTrail.test.ts` |
| `frontend/tests/hooks/pass22Features.test.tsx` | `frontend/tests/components/otherTabAnswer.test.tsx`, `frontend/tests/components/questionTemplates.test.tsx`, `frontend/tests/hooks/useSavedAnswerWatch.test.tsx` |
| `frontend/tests/hooks/pass23Merge.test.ts` | `frontend/tests/hooks/otherTabMerge.test.ts` |
| `frontend/tests/hooks/pass23Watch.test.tsx` | `frontend/tests/hooks/useSavedAnswerWatch.test.tsx` |
| `frontend/tests/hooks/pass25Shares.test.ts` | `frontend/tests/hooks/useShares.test.ts` |
| `frontend/tests/hooks/pass26Store.test.ts` | `frontend/tests/hooks/chatStoreRecords.test.ts` |
| `frontend/tests/hooks/pass27Store.test.ts` | `frontend/tests/hooks/chatStoreRecords.test.ts` |
| `frontend/tests/hooks/pass46Corpus.test.ts` | `frontend/tests/hooks/listingRaces.test.ts` |
| `frontend/tests/hooks/pass46Load.test.ts` | `frontend/tests/hooks/reloadAfterRename.test.ts` |
| `frontend/tests/hooks/pass46Merge.test.ts` | `frontend/tests/hooks/compactCopyMerge.test.ts` |
| `frontend/tests/hooks/pass47Hooks.test.ts` | `frontend/tests/api/apiKeyStorage.test.ts`, `frontend/tests/api/requestErrors.test.ts`, `frontend/tests/hooks/saveWarnings.test.ts`, `frontend/tests/hooks/useSavedAnswerWatch.test.tsx`, `frontend/tests/hooks/workspaceAccess.test.ts` |
| `frontend/tests/hooks/pass47Tabs.test.ts` | `frontend/tests/hooks/compactCopyMerge.test.ts`, `frontend/tests/hooks/listingRaces.test.ts`, `frontend/tests/hooks/useScopePresets.test.ts` |
| `frontend/tests/pass46App.test.tsx` | `frontend/tests/AppNotices.test.tsx`, `frontend/tests/AppSavedScopes.test.tsx` |
| `frontend/tests/styles/pass46Panels.test.ts` | `frontend/tests/styles/darkPanels.test.ts` |
| `frontend/tests/utils/pass11.test.ts` | `frontend/tests/utils/exportAnswers.test.ts`, `frontend/tests/utils/folderFiles.test.ts`, `frontend/tests/utils/ingestNotes.test.ts`, `frontend/tests/utils/narrowing.test.ts`, `frontend/tests/utils/usage.test.ts` |
| `frontend/tests/utils/pass12.test.ts` | `frontend/tests/hooks/savedAnswerStorage.test.ts`, `frontend/tests/utils/conversationList.test.ts`, `frontend/tests/utils/dates.test.ts`, `frontend/tests/utils/narrowing.test.ts`, `frontend/tests/utils/searchFilters.test.ts`, `frontend/tests/utils/snippet.test.ts`, `frontend/tests/utils/tags.test.ts`, `frontend/tests/utils/uploadValidation.test.ts` |
| `frontend/tests/utils/pass13.test.ts` | `frontend/tests/hooks/savedAnswerStorage.test.ts`, `frontend/tests/utils/csv.test.ts`, `frontend/tests/utils/ingestNotes.test.ts`, `frontend/tests/utils/narrowing.test.ts`, `frontend/tests/utils/questions.test.ts`, `frontend/tests/utils/searchFilters.test.ts` |
| `frontend/tests/utils/pass14Features.test.ts` | `frontend/tests/utils/citationFreshness.test.ts`, `frontend/tests/utils/exportAnswers.test.ts`, `frontend/tests/utils/ingestNotes.test.ts`, `frontend/tests/utils/scopePresets.test.ts` |
| `frontend/tests/utils/pass15.test.ts` | `frontend/tests/hooks/storedConversations.test.ts`, `frontend/tests/utils/answerVersions.test.ts`, `frontend/tests/utils/conversationList.test.ts`, `frontend/tests/utils/deepLink.test.ts`, `frontend/tests/utils/find.test.ts`, `frontend/tests/utils/review.test.ts`, `frontend/tests/utils/uploadValidation.test.ts`, `frontend/tests/utils/usage.test.ts` |
| `frontend/tests/utils/pass16.test.ts` | `frontend/tests/hooks/storedConversations.test.ts`, `frontend/tests/utils/answerVersions.test.ts`, `frontend/tests/utils/deepLink.test.ts`, `frontend/tests/utils/ingestNotes.test.ts` |
| `frontend/tests/utils/pass20.test.ts` | `frontend/tests/hooks/chatStoreTabs.test.ts`, `frontend/tests/utils/answerVersions.test.ts`, `frontend/tests/utils/deepLink.test.ts`, `frontend/tests/utils/review.test.ts` |
| `frontend/tests/utils/pass20History.test.ts` | `frontend/tests/utils/historyBackup.test.ts` |
| `frontend/tests/utils/pass21Trash.test.ts` | `frontend/tests/utils/trash.test.ts` |
| `frontend/tests/utils/pass24Keys.test.ts` | `frontend/tests/utils/keyAccess.test.ts` |
| `frontend/tests/utils/pass42PdfQuote.test.ts` | `frontend/tests/utils/pdfQuote.test.ts` |
| `frontend/tests/utils/pass42SectionDiff.test.ts` | `frontend/tests/utils/textDiff.test.ts` |
| `frontend/tests/utils/pass45.test.ts` | `frontend/tests/utils/extraction.test.ts`, `frontend/tests/utils/textDiff.test.ts` |
| `frontend/tests/utils/pass46.test.ts` | `frontend/tests/utils/collected.test.ts`, `frontend/tests/utils/exportAnswers.test.ts` |
| `frontend/tests/utils/pass53.test.ts` | `frontend/tests/utils/csv.test.ts`, `frontend/tests/utils/dates.test.ts`, `frontend/tests/utils/exportAnswers.test.ts`, `frontend/tests/utils/relativeTime.test.ts` |
