// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { TestRouter } from '@/test/TestRouter';
import { TestQueryProvider } from '@/test/TestQueryProvider';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { SidebarProvider } from '@/components/ui/sidebar';
import i18n from '@/i18n';

const apiMocks = vi.hoisted(() => ({
  listAssistantRuntimeProfiles: vi.fn(),
}));

const assistantMocks = vi.hoisted(() => ({
  ensurePrimaryAssistant: vi.fn(),
  listAssistants: vi.fn(),
}));

vi.mock('@/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api')>()),
  ...apiMocks,
}));

vi.mock('./api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./api')>()),
  ...assistantMocks,
}));

const { AssistantRail } = await import('./AssistantRail');

afterEach(cleanup);
beforeAll(async () => {
  vi.stubGlobal(
    'matchMedia',
    vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }),
  );
  await i18n.changeLanguage('en');
});
beforeEach(() => {
  apiMocks.listAssistantRuntimeProfiles.mockReset();
  assistantMocks.ensurePrimaryAssistant.mockReset();
  assistantMocks.listAssistants.mockReset();
});

function renderRail() {
  return render(
    <TestQueryProvider>
      <TestRouter initialEntries={['/agents']}>
        <SidebarProvider>
          <AssistantRail sessions={[]} activeSessionId={null} />
        </SidebarProvider>
      </TestRouter>
    </TestQueryProvider>,
  );
}

describe('AssistantRail', () => {
  it('offers a create link and never calls ensurePrimaryAssistant when user has no assistants', async () => {
    apiMocks.listAssistantRuntimeProfiles.mockResolvedValue([
      { name: 'hermes', engine_kind: 'assistant', display_name: 'Hermes' },
    ]);
    assistantMocks.listAssistants.mockResolvedValue([]);

    renderRail();

    const createRow = await screen.findByTestId('assistant-empty-create');
    const link = createRow.querySelector('a');
    expect(link?.getAttribute('href')).toBe('/manage/assistants/new');
    expect(assistantMocks.ensurePrimaryAssistant).not.toHaveBeenCalled();
  });

  it('renders user-created assistants without showing the empty-state create row', async () => {
    apiMocks.listAssistantRuntimeProfiles.mockResolvedValue([
      { name: 'hermes', engine_kind: 'assistant', display_name: 'Hermes' },
    ]);
    assistantMocks.listAssistants.mockResolvedValue([
      {
        assistant_id: 'asst_user_1',
        owner_id: 'user-1',
        display_name: 'Research Buddy',
        engine_kind: 'assistant',
        runtime_profile_name: 'hermes',
      },
    ]);

    renderRail();

    await screen.findByText('Research Buddy');
    expect(screen.queryByTestId('assistant-empty-create')).toBeNull();
    expect(assistantMocks.ensurePrimaryAssistant).not.toHaveBeenCalled();
  });

  it('stays hidden when no assistant runtime profile is available', async () => {
    apiMocks.listAssistantRuntimeProfiles.mockResolvedValue([]);

    renderRail();

    await waitFor(() => expect(apiMocks.listAssistantRuntimeProfiles).toHaveBeenCalledTimes(1));
    expect(screen.queryByTestId('assistant-rail')).toBeNull();
    expect(assistantMocks.listAssistants).not.toHaveBeenCalled();
    expect(assistantMocks.ensurePrimaryAssistant).not.toHaveBeenCalled();
  });
});
