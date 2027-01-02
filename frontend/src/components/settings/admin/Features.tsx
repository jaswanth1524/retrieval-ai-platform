import type { PublicConfigResponse } from '../../../api/types';
import { linesFor, SERVER_FEATURES } from '../../../utils/serverFeatures';

/** What is switched off on this server and how to turn it on: a feature that is off
 *  shows nothing anywhere else, so nobody learned it was there. */
export default function Features({ config }: { config: PublicConfigResponse }) {
  // An older server doesn't report every flag: not known isn't off.
  const off = SERVER_FEATURES.filter((feature) => config[feature.flag] === false);
  return (
    <section data-testid="settings-features">
      <h4 className="settings__subhead">Features</h4>
      {off.length === 0 ? (
        <p className="settings__hint">The server reports none of its optional features as off.</p>
      ) : (
        <>
          <p className="settings__hint">
            Off on this server. To turn one on, put its line in the server’s <code>.env</code> and
            restart it.
          </p>
          <ul className="settings__features">
            {off.map((feature) => (
              <li key={feature.flag} data-testid="feature-off">
                <strong>{feature.name}</strong>
                <span>{feature.does}</span>
                {feature.needs && <span className="settings__feature-needs">{feature.needs}</span>}
                <code className="mono">{linesFor(feature, config).join('\n')}</code>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
