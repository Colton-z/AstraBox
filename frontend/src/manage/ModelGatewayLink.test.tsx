// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '@/i18n';

const useAdminIntegrations = vi.hoisted(() => vi.fn());

vi.mock('@/hooks/useAdminIntegrations', () => ({
  useAdminIntegrations,
}));

import { ModelGatewayLink } from './ModelGatewayLink';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});

beforeEach(() => {
  useAdminIntegrations.mockReset();
});

afterEach(cleanup);

describe('ModelGatewayLink', () => {
  it('hides gateway admin links and errors from non-admin users', () => {
    useAdminIntegrations.mockReturnValue({
      isAdmin: false,
      data: {
        services: [
          {
            id: 'gw-1',
            name: 'Model Gateway',
            category: 'model_gateway',
            admin_url: 'https://gateway.internal.example/ui',
          },
        ],
      },
      error: new Error('FORBIDDEN'),
    });

    const { container } = render(<ModelGatewayLink />);
    expect(container.innerHTML).toBe('');
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('renders safe model gateway links for administrators', () => {
    useAdminIntegrations.mockReturnValue({
      isAdmin: true,
      data: {
        services: [
          {
            id: 'gw-1',
            name: 'Team Gateway',
            category: 'model_gateway',
            admin_url: '/gateway-console',
          },
          {
            id: 'id-1',
            name: 'Identity',
            category: 'identity',
            admin_url: '/identity-console',
          },
          {
            id: 'gw-bad',
            name: 'Unsafe Gateway',
            category: 'model_gateway',
            admin_url: 'javascript:alert(1)',
          },
        ],
      },
      error: undefined,
    });

    render(<ModelGatewayLink />);
    const links = screen.getAllByRole('link');
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute('href')).toBe('/gateway-console');
    expect(links[0].getAttribute('rel')).toBe('noopener noreferrer');
  });

  it('reports integration load failures to administrators', () => {
    useAdminIntegrations.mockReturnValue({
      isAdmin: true,
      data: undefined,
      error: new Error('boom'),
    });

    render(<ModelGatewayLink />);
    expect(screen.getByRole('alert').textContent).toContain('Integrated service links are unavailable.');
  });
});
