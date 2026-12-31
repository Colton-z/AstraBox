// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import i18n from '@/i18n';
import { ConsoleCopyValue } from './ConsoleCopyValue';
import { ConsoleTable, type ConsoleColumn } from './ConsoleTable';

afterEach(cleanup);
beforeAll(async () => {
  await i18n.changeLanguage('en');
});

type SampleRow = {
  id: string;
  name: string;
  model: string;
};

const COLUMNS: ConsoleColumn<SampleRow>[] = [
  { key: 'name', header: 'Name', intent: 'name', cell: (row) => row.name, sortKey: 'name' },
  { key: 'model', header: 'Model', intent: 'identifier', cell: (row) => row.model },
];

describe('ConsoleCopyValue', () => {
  it('renders a truncated mono value and copies the full value on click', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });

    const fullId = 'sess_0123456789abcdef0123456789abcdef';
    render(<ConsoleCopyValue value={fullId} label="Session ID" fixedField />);

    expect(screen.getByText(fullId).className).toContain('t-mono');
    expect(screen.getByText(fullId).className).toContain('truncate');

    const copyBtn = screen.getByRole('button', { name: 'Copy Session ID' });
    fireEvent.click(copyBtn);

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(fullId));
    await waitFor(() => expect(copyBtn.getAttribute('aria-label')).toBe('Copied'));
  });
});

describe('ConsoleTable mobile responsive structure', () => {
  it('constrains outer width, attaches data-label metadata, and keeps sort controls reachable', () => {
    const onSortChange = vi.fn();
    render(
      <ConsoleTable
        columns={COLUMNS}
        rows={[{ id: '1', name: 'Alpha', model: 'deepseek-v4-flash' }]}
        rowKey={(row) => row.id}
        onRowClick={vi.fn()}
        sort={{ key: 'name', descending: false }}
        onSortChange={onSortChange}
      />,
    );

    const container = screen.getByTestId('console-table');
    expect(container.className).toContain('w-full');
    expect(container.className).toContain('min-w-0');
    expect(container.className).toContain('max-w-full');

    const modelCell = screen.getByText('deepseek-v4-flash').closest('td');
    expect(modelCell?.getAttribute('data-label')).toBe('Model');
    expect(modelCell?.className).toContain('before:content-[attr(data-label)]');

    const nameCell = screen.getByText('Alpha').closest('td');
    expect(nameCell?.getAttribute('data-label')).toBeNull();

    const sortButton = screen.getByTestId('console-sort-name');
    fireEvent.click(sortButton);
    expect(onSortChange).toHaveBeenCalledWith({ key: 'name', descending: true });
  });

  it('uses sr-only responsive hiding for non-sortable table headers', () => {
    render(
      <ConsoleTable
        columns={[{ key: 'model', header: 'Model', intent: 'identifier', cell: (row) => row.model }]}
        rows={[{ id: '1', name: 'Alpha', model: 'deepseek-v4-flash' }]}
        rowKey={(row) => row.id}
      />,
    );

    const thead = document.querySelector('thead');
    expect(thead?.className).toContain('sr-only');
    expect(thead?.className).toContain('md:not-sr-only');
  });
});
