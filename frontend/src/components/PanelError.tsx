import type { ReactNode } from 'react';
import './PanelError.css';

interface PanelErrorProps {
  message: string;
  /** Load the list again; without it only the message shows. */
  onRetry?: () => void;
  /** The panel's own message class, for its spacing and colours. */
  className?: string;
  /** What stays usable above the error (a panel's filter): changing it may load fine. */
  children?: ReactNode;
}

/** A rail list that couldn't load: the reason, and a way to try again without closing
 *  and reopening the panel (the only way there was). */
function PanelError({ message, onRetry, className, children }: PanelErrorProps) {
  return (
    <div className="panel-error">
      {children}
      <p className={className} role="alert">
        {message}
      </p>
      {onRetry && (
        <button type="button" className="panel-error__retry" onClick={onRetry} data-testid="panel-retry">
          Try again
        </button>
      )}
    </div>
  );
}

export default PanelError;
