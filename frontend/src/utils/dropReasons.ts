// Reasons whose raw name reads poorly; any other (including one a newer server adds)
// is shown with its underscores replaced.
const DROP_REASON_LABELS: Record<string, string> = {
  context_limit: 'beyond context limit',
  context_budget: 'over context budget',
  relative_cut: 'far below the best',
};

/** A trace's ``drop_reason`` in words (the inspector, the trace diff). */
export function dropReasonLabel(reason: string): string {
  return DROP_REASON_LABELS[reason] ?? reason.replace(/_/g, ' ');
}
