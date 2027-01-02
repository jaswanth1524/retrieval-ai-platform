import { describe, expect, it, vi } from 'vitest';
import { copyText } from '../../src/utils/clipboard';

describe('copyText', () => {
  it('copies on plain HTTP too, where there is no Clipboard API', async () => {
    const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    const exec = vi.fn(() => true);
    Object.defineProperty(document, 'execCommand', { value: exec, configurable: true });
    try {
      await expect(copyText('Ten days [1].')).resolves.toBe(true);
      expect(exec).toHaveBeenCalledWith('copy');
    } finally {
      if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
    }
  });
});
