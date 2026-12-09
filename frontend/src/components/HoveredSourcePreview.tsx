import { useHoveredCitation, type HoveredCitationStore } from '../hooks/useCitationPreview';
import SourcePreview from './SourcePreview';

/** The preview of the citation the pointer rests on: subscribed here alone, so a hover
 *  re-renders this and not the app around it. */
export default function HoveredSourcePreview({ store }: { store: HoveredCitationStore }) {
  const hovered = useHoveredCitation(store);
  return hovered ? <SourcePreview citation={hovered} /> : null;
}
