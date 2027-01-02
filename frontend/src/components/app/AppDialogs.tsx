import { lazy, Suspense } from 'react';
import type { ComponentProps } from 'react';
import type BatchDialogComponent from '../BatchDialog';
import type ExtractionDialogComponent from '../corpus/ExtractionDialog';
import type RegistersDialogComponent from '../corpus/RegistersDialog';
import LazyChunkBoundary from '../LazyChunkBoundary';
import Presence from '../Presence';
import type VerifyDialogComponent from '../VerifyDialog';
// Types only (erased at build): the code itself stays in the lazy chunks below.
import type CommandPaletteComponent from '../CommandPalette';
import type DocumentViewerComponent from '../DocumentViewer';
import type InspectorComponent from '../Inspector';
import type SettingsModalComponent from '../SettingsModal';
import type SharedViewComponent from '../SharedView';
import type ShortcutsDialogComponent from '../ShortcutsDialog';
import type SummaryDialogComponent from '../SummaryDialog';

// The rail's lazy-loaded overlays, each its own chunk: the first paint (thread and
// composer) doesn't wait on their code.
const CommandPalette = lazy(() => import('../CommandPalette'));
const DocumentViewer = lazy(() => import('../DocumentViewer'));
const Inspector = lazy(() => import('../Inspector'));
const SettingsModal = lazy(() => import('../SettingsModal'));
const SummaryDialog = lazy(() => import('../SummaryDialog'));
const ShortcutsDialog = lazy(() => import('../ShortcutsDialog'));
const SharedView = lazy(() => import('../SharedView'));
// Opened from the palette or a selection only: not in the first paint's bundle.
const BatchDialog = lazy(() => import('../BatchDialog'));
const VerifyDialog = lazy(() => import('../VerifyDialog'));
const ExtractionDialog = lazy(() => import('../corpus/ExtractionDialog'));
const RegistersDialog = lazy(() => import('../corpus/RegistersDialog'));

type PropsOf<T extends (props: never) => unknown> = Parameters<T>[0];
type Shown<P> = P | null | false | undefined;

/** Each dialog's props while it is open (falsy when closed: Presence keeps the last
 *  ones while it fades out). */
export interface AppDialogsProps {
  /** A dialog's code failed to load: close them all. */
  onChunkError: () => void;
  inspector: Shown<ComponentProps<typeof InspectorComponent>>;
  palette: Shown<ComponentProps<typeof CommandPaletteComponent>>;
  shortcuts: Shown<ComponentProps<typeof ShortcutsDialogComponent>>;
  batch: Shown<PropsOf<typeof BatchDialogComponent>>;
  extraction: Shown<PropsOf<typeof ExtractionDialogComponent>>;
  registers: Shown<PropsOf<typeof RegistersDialogComponent>>;
  verify: Shown<PropsOf<typeof VerifyDialogComponent>>;
  share: Shown<ComponentProps<typeof SharedViewComponent>>;
  summary: Shown<ComponentProps<typeof SummaryDialogComponent>>;
  settings: Shown<ComponentProps<typeof SettingsModalComponent>>;
  viewer: Shown<ComponentProps<typeof DocumentViewerComponent>>;
}

/** App's dialogs and overlays (moved out of App, pass 33); Presence fades each out. */
export default function AppDialogs({
  onChunkError,
  inspector,
  palette,
  shortcuts,
  batch,
  extraction,
  registers,
  verify,
  share,
  summary,
  settings,
  viewer,
}: AppDialogsProps) {
  return (
    <LazyChunkBoundary onDismiss={onChunkError}>
      {/* A boundary each: one dialog's code still loading used to hide every other
          (an open Inspector vanished on the first ⌘K) and undo their focus. */}
      <Suspense fallback={null}>
        <Presence when={inspector}>{(props) => (props ? <Inspector {...props} /> : null)}</Presence>
      </Suspense>
      <Suspense fallback={null}>
        <Presence when={palette}>{(props) => (props ? <CommandPalette {...props} /> : null)}</Presence>
      </Suspense>
      <Suspense fallback={null}>
        <Presence when={shortcuts}>{(props) => (props ? <ShortcutsDialog {...props} /> : null)}</Presence>
      </Suspense>
      <Suspense fallback={null}>
        <Presence when={batch}>{(props) => (props ? <BatchDialog {...props} /> : null)}</Presence>
      </Suspense>
      <Suspense fallback={null}>
        <Presence when={verify}>{(props) => (props ? <VerifyDialog {...props} /> : null)}</Presence>
      </Suspense>
      <Suspense fallback={null}>{extraction && <ExtractionDialog {...extraction} />}</Suspense>
      <Suspense fallback={null}>{registers && <RegistersDialog {...registers} />}</Suspense>
      <Suspense fallback={null}>{share && <SharedView key={share.shareId} {...share} />}</Suspense>
      <Suspense fallback={null}>
        <Presence when={summary}>{(props) => (props ? <SummaryDialog {...props} /> : null)}</Presence>
      </Suspense>
      <Suspense fallback={null}>
        <Presence when={settings}>{(props) => (props ? <SettingsModal {...props} /> : null)}</Presence>
      </Suspense>
      <Suspense fallback={null}>
        <Presence when={viewer}>{(props) => (props ? <DocumentViewer {...props} /> : null)}</Presence>
      </Suspense>
    </LazyChunkBoundary>
  );
}
