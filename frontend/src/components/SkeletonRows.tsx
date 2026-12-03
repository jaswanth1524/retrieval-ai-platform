import './SkeletonRows.css';

interface SkeletonRowsProps {
  /** How many placeholder rows. */
  rows?: number;
  /** Read by screen readers in place of the shimmer (the rows themselves are hidden). */
  label?: string;
}

// Shimmering placeholder rows while a panel or list loads: the space it will take is
// held, so the content arrives without the layout jumping (a lone "Loading…" did).
function SkeletonRows({ rows = 3, label = 'Loading…' }: SkeletonRowsProps) {
  return (
    <div className="skeleton-rows" role="status" data-testid="skeleton-rows">
      <span className="visually-hidden">{label}</span>
      {Array.from({ length: rows }, (_, index) => (
        <div key={index} className="skeleton-rows__row" aria-hidden="true">
          <span className="skeleton-rows__bar skeleton-rows__bar--title" />
          <span className="skeleton-rows__bar skeleton-rows__bar--line" />
        </div>
      ))}
    </div>
  );
}

/** The fallback while a rail panel's code loads. */
export function PanelLoading() {
  return <SkeletonRows rows={4} label="Loading the panel…" />;
}

export default SkeletonRows;
