import { lazy, Suspense } from 'react';
import type { ComponentProps } from 'react';
import BatchDialog from '../BatchDialog';
import LazyChunkBoundary from '../LazyChunkBoundary';
import Presence from '../Presence';
import VerifyDialog from '../VerifyDialog';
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
  batch: Shown<PropsOf<typeof BatchDialog>>;
  verify: Shown<PropsOf<typeof VerifyDialog>>;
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
  verify,
  share,
  summary,
  settings,
  viewer,
}: AppDialogsProps) {
  return (
    <LazyChunkBoundary onDismiss={onChunkError}>
      <Suspense fallback={null}>
        <Presence when={inspector}>{(props) => (props ? <Inspector {...props} /> : null)}</Presence>
        <Presence when={palette}>{(props) => (props ? <CommandPalette {...props} /> : null)}</Presence>
        <Presence when={shortcuts}>{(props) => (props ? <ShortcutsDialog {...props} /> : null)}</Presence>
        <Presence when={batch}>{(props) => (props ? <BatchDialog {...props} /> : null)}</Presence>
        <Presence when={verify}>{(props) => (props ? <VerifyDialog {...props} /> : null)}</Presence>
        {share && <SharedView {...share} />}
        <Presence when={summary}>{(props) => (props ? <SummaryDialog {...props} /> : null)}</Presence>
        <Presence when={settings}>{(props) => (props ? <SettingsModal {...props} /> : null)}</Presence>
        <Presence when={viewer}>{(props) => (props ? <DocumentViewer {...props} /> : null)}</Presence>
      </Suspense>
    </LazyChunkBoundary>
  );
}
