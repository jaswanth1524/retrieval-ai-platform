import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api, getApiKey, setApiKey } from '../../src/api/client';
import SettingsModal from '../../src/components/SettingsModal';

/* The word list and the workspace's settings, edited in Settings: they have Save buttons
   of their own, and the dialog's Save used to drop what was typed in them. */

const CONFIG = {
  llm_provider: 'ollama',
  llm_model: 'llama3.1:8b',
  llm_temperature: 0,
  ollama_available: true,
  openai_available: false,
  rerank_top_k: 8,
  max_context_chunks: 6,
  rerank_top_k_limit: 50,
  max_context_chunks_limit: 20,
  llm_temperature_max: 2,
};

let putList: ReturnType<typeof vi.spyOn>;
let putSettings: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  vi.spyOn(api, 'glossary').mockResolvedValue({
    workspace: 'default',
    entries: [{ term: 'PTO', meaning: 'annual leave' }],
  });
  vi.spyOn(api, 'workspaceSettings').mockResolvedValue({ settings: {}, effective: { rerank_min_score: 0.15 } } as never);
  putList = vi
    .spyOn(api, 'putGlossary')
    .mockImplementation(async (workspace, entries) => ({ workspace, entries })) as never;
  putSettings = vi
    .spyOn(api, 'putWorkspaceSettings')
    .mockImplementation(async (_workspace, settings) => ({ settings, effective: settings }) as never) as never;
  vi.spyOn(api, 'answerCache').mockRejectedValue(new ApiClientError('off', 404));
  vi.spyOn(api, 'listBackups').mockRejectedValue(new ApiClientError('off', 404));
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

async function openAdministration() {
  const props = { onClose: vi.fn(), onSaved: vi.fn(), onOverridesChange: vi.fn() };
  render(
    <SettingsModal
      config={CONFIG as never}
      overrides={{ rerankTopK: null, maxContextChunks: null, llmTemperature: null } as never}
      showAdmin
      {...props}
    />,
  );
  toggleAdministration(true);
  const list = await screen.findByTestId('word-list-text');
  const bar = await screen.findByTestId('workspace-settings-min-score');
  return { ...props, list, bar };
}

function toggleAdministration(open: boolean) {
  const details = screen.getByTestId('settings-admin-toggle') as HTMLDetailsElement;
  details.open = open;
  fireEvent(details, new Event('toggle'));
}

const type = (box: HTMLElement, value: string) => fireEvent.change(box, { target: { value } });
const save = () => userEvent.click(screen.getByTestId('settings-save'));

describe('Save, with the word list and the workspace’s settings edited', () => {
  it('saves both, then closes', async () => {
    const { list, bar, onClose, onSaved } = await openAdministration();
    type(list, 'WFH = working from home');
    type(bar, '0.3');
    await save();
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(putList).toHaveBeenCalledExactlyOnceWith('default', [{ term: 'WFH', meaning: 'working from home' }]);
    expect(putSettings).toHaveBeenCalledExactlyOnceWith('default', { rerank_min_score: 0.3 });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it('sends only what was changed', async () => {
    const { list, onClose } = await openAdministration();
    type(list, 'PTO = annual leave\n');
    type(list, 'PTO = annual leave');
    await save();
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(putList).not.toHaveBeenCalled();
    expect(putSettings).not.toHaveBeenCalled();
  });

  it('stays open with the error when one fails, and changes nothing else', async () => {
    putList.mockRejectedValueOnce(new ApiClientError("'WFH' is listed twice.", 422));
    const { list, bar, onClose, onSaved, onOverridesChange } = await openAdministration();
    type(list, 'WFH = home\nWFH = house');
    type(bar, '0.3');
    await save();
    expect(await screen.findByRole('alert')).toHaveTextContent("The word list wasn’t saved: 'WFH' is listed twice.");
    expect(list).toHaveValue('WFH = home\nWFH = house');
    expect(onClose).not.toHaveBeenCalled();
    expect(onSaved).not.toHaveBeenCalled();
    expect(onOverridesChange).not.toHaveBeenCalled();

    // The one that was saved isn't sent twice.
    await save();
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(putSettings).toHaveBeenCalledTimes(1);
    expect(putList).toHaveBeenCalledTimes(2);
  });

  it('says which line of the word list is wrong, without asking the server', async () => {
    const { list, onClose } = await openAdministration();
    type(list, 'PTO = annual leave\nWFH');
    await save();
    expect(await screen.findByRole('alert')).toHaveTextContent('Line 2 isn’t “term = meaning”.');
    expect(putList).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('saves them with the key in use, before a new one is stored', async () => {
    setApiKey('old');
    const { list, onClose } = await openAdministration();
    let keyThen = '';
    putList.mockImplementationOnce(async (workspace: string, entries: unknown) => {
      keyThen = getApiKey();
      return { workspace, entries };
    });
    type(list, 'WFH = working from home');
    type(screen.getByTestId('settings-api-key'), 'new');
    await save();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(keyThen).toBe('old');
    expect(getApiKey()).toBe('new');
    setApiKey('');
  });

  it('keeps what was typed when Administration is folded away', async () => {
    const { list, onClose } = await openAdministration();
    type(list, 'WFH = working from home');
    toggleAdministration(false);
    toggleAdministration(true);
    expect(screen.getByTestId('word-list-text')).toHaveValue('WFH = working from home');
    toggleAdministration(false);
    await save();
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(putList).toHaveBeenCalledTimes(1);
  });
});

describe('closing with either unsaved', () => {
  const ways: [string, () => unknown][] = [
    ['the close button', () => userEvent.click(screen.getByTestId('settings-close'))],
    ['Cancel', () => userEvent.click(screen.getByRole('button', { name: 'Cancel' }))],
    ['Escape', () => userEvent.keyboard('{Escape}')],
    ['a click outside', () => void fireEvent.mouseDown(screen.getByTestId('settings-backdrop'))],
  ];
  it.each(ways)('asks first: %s', async (_name, close) => {
    const { list, onClose } = await openAdministration();
    type(list, 'WFH = working from home');
    await act(async () => void (await close()));
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByText('The word list isn’t saved. Close anyway?')).toBeInTheDocument();

    // Not closed: what was typed is there, and Save works.
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByText(/Close anyway/)).toBeNull();
    expect(list).toHaveValue('WFH = working from home');

    await act(async () => void (await close()));
    await userEvent.click(screen.getByTestId('settings-discard'));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(putList).not.toHaveBeenCalled();
  });

  it('closes at once when neither was changed', async () => {
    const { onClose } = await openAdministration();
    await userEvent.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('does nothing more when a save ends after the dialog was closed', async () => {
    const { list, onClose, onSaved } = await openAdministration();
    let answer!: (value: unknown) => void;
    putList.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)) as never);
    type(list, 'WFH = working from home');
    await save();
    await userEvent.click(screen.getByTestId('settings-close'));
    await userEvent.click(screen.getByTestId('settings-discard'));
    expect(onClose).toHaveBeenCalledTimes(1);
    await act(async () => answer({ workspace: 'default', entries: [] }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onSaved).not.toHaveBeenCalled();
  });
});
