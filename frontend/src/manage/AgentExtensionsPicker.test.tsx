// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';

import i18n from '@/i18n';
import { TestRouter } from '@/test/TestRouter';
import type { EnginePackageKind, UserMcpServer, UserPlugin, UserSkill } from '@/types';
import {
  AgentMcpServersField,
  AgentPackagesField,
  AgentSkillsField,
  buildSkillDescriptor,
  parseSkillDescriptorParts,
  resolveCompatiblePackageKind,
} from './AgentExtensionsPicker';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});

afterEach(() => {
  cleanup();
});

const PERSONAL_MCP: UserMcpServer[] = [
  {
    server_id: 'umcp_docs',
    org_id: 'org_1',
    owner_user_id: 'u_1',
    name: 'docs',
    url: 'https://mcp.example.com/docs',
    transport: 'streamable_http',
    auth_type: 'bearer',
    header_name: null,
    has_secret: true,
    description: 'Documentation search',
    enabled: true,
    created_at: '2026-12-30T00:00:00Z',
    updated_at: '2026-12-30T00:00:00Z',
  },
];

const PERSONAL_SKILLS: UserSkill[] = [
  {
    skill_id: 'uskill_1',
    name: 'skill-creator',
    source: 'https://github.com/anthropics/skills.git@main#skills/skill-creator',
    description: 'Creates new skills',
    created_at: '2026-12-30T00:00:00Z',
    updated_at: '2026-12-30T00:00:00Z',
  },
];

describe('AgentExtensionsPicker helpers', () => {
  it('builds and parses Git skill descriptors cleanly', () => {
    expect(buildSkillDescriptor('https://github.com/anthropics/skills.git', 'main', 'skills/skill-creator'))
      .toBe('https://github.com/anthropics/skills.git@main#skills/skill-creator');
    expect(buildSkillDescriptor('https://github.com/anthropics/skills.git@v2#skills/demo', '', ''))
      .toBe('https://github.com/anthropics/skills.git@v2#skills/demo');
    expect(parseSkillDescriptorParts('https://github.com/anthropics/skills.git@main#skills/skill-creator'))
      .toEqual({
        repo: 'https://github.com/anthropics/skills.git',
        ref: 'main',
        path: 'skills/skill-creator',
        name: 'skill-creator',
      });
  });
});

describe('AgentMcpServersField', () => {
  it('toggles personal MCP servers and supports inline custom add without opening JSON', () => {
    const onChange = vi.fn();
    function Harness() {
      const [val, setVal] = useState<unknown>({});
      return (
        <TestRouter>
          <AgentMcpServersField
            id="mcp-test"
            value={val}
            onChange={(next) => {
              setVal(next);
              onChange(next);
            }}
            onInvalid={() => undefined}
            disabled={false}
            personalServers={PERSONAL_MCP}
          />
        </TestRouter>
      );
    }
    render(<Harness />);
    expect(screen.getByTestId('agent-mcp-personal-list')).toBeTruthy();

    fireEvent.click(screen.getByRole('checkbox', { name: /docs/i }));
    expect(onChange).toHaveBeenLastCalledWith({
      docs: { type: 'http', url: 'https://mcp.example.com/docs' },
    });

    fireEvent.click(screen.getByTestId('agent-mcp-add-toggle'));
    fireEvent.change(screen.getByLabelText('Server name'), { target: { value: 'bio' } });
    fireEvent.change(screen.getByLabelText('Remote URL'), { target: { value: 'https://bio.example.com/mcp' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));

    expect(onChange).toHaveBeenLastCalledWith({
      docs: { type: 'http', url: 'https://mcp.example.com/docs' },
      bio: { type: 'http', url: 'https://bio.example.com/mcp' },
    });

    fireEvent.click(screen.getByRole('button', { name: 'Remove bio' }));
    expect(onChange).toHaveBeenLastCalledWith({
      docs: { type: 'http', url: 'https://mcp.example.com/docs' },
    });

    // Uncheck personal MCP
    fireEvent.click(screen.getByRole('checkbox', { name: /docs/i }));
    expect(onChange).toHaveBeenLastCalledWith({});
  });
});

describe('AgentSkillsField', () => {
  it('toggles personal and peer skills and adds custom Git skills inline', () => {
    const onChange = vi.fn();
    function Harness() {
      const [val, setVal] = useState<unknown>([]);
      return (
        <TestRouter>
          <AgentSkillsField
            id="skills-test"
            value={val}
            onChange={(next) => {
              setVal(next);
              onChange(next);
            }}
            onInvalid={() => undefined}
            disabled={false}
            personalSkills={PERSONAL_SKILLS}
            peerSkills={['https://github.com/example/peer-skill.git']}
          />
        </TestRouter>
      );
    }
    render(<Harness />);
    fireEvent.click(screen.getByRole('checkbox', { name: /skill-creator/i }));
    expect(onChange).toHaveBeenLastCalledWith([PERSONAL_SKILLS[0].source]);

    fireEvent.click(screen.getByRole('checkbox', { name: /peer-skill/i }));
    expect(onChange).toHaveBeenLastCalledWith([
      PERSONAL_SKILLS[0].source,
      'https://github.com/example/peer-skill.git',
    ]);

    fireEvent.click(screen.getByTestId('agent-skills-add-toggle'));
    fireEvent.change(screen.getByLabelText('Git repository URL'), {
      target: { value: 'https://github.com/example/bio-analysis.git' },
    });
    fireEvent.change(screen.getByLabelText('Branch / Tag (optional)'), {
      target: { value: 'main' },
    });
    fireEvent.change(screen.getByLabelText('Subdirectory path (optional)'), {
      target: { value: 'skills/fasta' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));

    expect(onChange).toHaveBeenLastCalledWith([
      PERSONAL_SKILLS[0].source,
      'https://github.com/example/peer-skill.git',
      'https://github.com/example/bio-analysis.git@main#skills/fasta',
    ]);

    fireEvent.click(
      screen.getByRole('button', {
        name: 'Remove https://github.com/example/bio-analysis.git@main#skills/fasta',
      }),
    );
    expect(onChange).toHaveBeenLastCalledWith([
      PERSONAL_SKILLS[0].source,
      'https://github.com/example/peer-skill.git',
    ]);
  });
});

const PERSONAL_PLUGINS: UserPlugin[] = [
  {
    plugin_id: 'uplug_fe',
    name: 'frontend-design',
    kind: 'claude-plugin',
    url: 'https://github.com/anthropics/claude-plugins-official.git',
    protocol: 'https',
    branch: 'main',
    depth: 1,
    paths: ['plugins/frontend-design'],
    description: 'Frontend design plugin',
    created_at: '2026-12-30T00:00:00Z',
    updated_at: '2026-12-30T00:00:00Z',
  },
  {
    plugin_id: 'uplug_hermes',
    name: 'hermes-only',
    kind: 'hermes-plugin',
    url: 'https://github.com/example/hermes-only.git',
    protocol: 'https',
    branch: 'main',
    depth: 1,
    paths: [],
    description: null,
    created_at: '2026-12-30T00:00:00Z',
    updated_at: '2026-12-30T00:00:00Z',
  },
];

const CLAUDE_KINDS: EnginePackageKind[] = [
  { name: 'claude-plugin', label: 'Claude Code plugin', help: '', sources: ['git'], takes_effect: 'next_conversation' },
];

const CODEX_KINDS: EnginePackageKind[] = [
  { name: 'codex-plugin', label: 'Codex plugin', help: '', sources: ['git'], takes_effect: 'next_conversation' },
];

describe('AgentPackagesField', () => {
  it('resolves cross-engine plugin compatibility cleanly', () => {
    expect(resolveCompatiblePackageKind('claude-plugin', ['claude-plugin']))
      .toEqual({ targetKind: 'claude-plugin', adapted: false });
    expect(resolveCompatiblePackageKind('claude-plugin', ['codex-plugin']))
      .toEqual({ targetKind: 'codex-plugin', adapted: true });
    expect(resolveCompatiblePackageKind('agent-plugin', ['codex-plugin']))
      .toEqual({ targetKind: 'codex-plugin', adapted: true });
    expect(resolveCompatiblePackageKind('hermes-plugin', ['codex-plugin'])).toBeNull();
    expect(resolveCompatiblePackageKind('claude-plugin', [])).toBeNull();
  });

  it('auto-adapts claude-plugin to codex-plugin on Codex and disables incompatible plugins', () => {
    const onChange = vi.fn();
    function Harness() {
      const [val, setVal] = useState<unknown>([]);
      return (
        <TestRouter>
          <AgentPackagesField
            id="pkg-codex"
            value={val}
            onChange={(next) => {
              setVal(next);
              onChange(next);
            }}
            onInvalid={() => undefined}
            disabled={false}
            personalPlugins={PERSONAL_PLUGINS}
            supportedKinds={CODEX_KINDS}
          />
        </TestRouter>
      );
    }
    render(<Harness />);
    expect(screen.getByText('→ codex-plugin')).toBeTruthy();
    const hermesCheckbox = screen.getByRole('checkbox', { name: /hermes-only/i });
    expect((hermesCheckbox as HTMLButtonElement).disabled || hermesCheckbox.getAttribute('aria-disabled') === 'true').toBe(true);

    fireEvent.click(screen.getByRole('checkbox', { name: /frontend-design/i }));
    expect(onChange).toHaveBeenLastCalledWith([
      {
        kind: 'codex-plugin',
        url: 'https://github.com/anthropics/claude-plugins-official.git',
        protocol: 'https',
        branch: 'main',
        depth: 1,
        paths: ['plugins/frontend-design'],
      },
    ]);
  });

  it('supports inline custom plugin add on Claude Code and shows notice on dsh/pi', () => {
    const onChange = vi.fn();
    const view = render(
      <TestRouter>
        <AgentPackagesField
          id="pkg-claude"
          value={[]}
          onChange={onChange}
          onInvalid={() => undefined}
          disabled={false}
          personalPlugins={[]}
          supportedKinds={CLAUDE_KINDS}
        />
      </TestRouter>,
    );
    fireEvent.click(screen.getByTestId('agent-packages-add-toggle'));
    fireEvent.change(screen.getByLabelText('Git repository URL'), {
      target: { value: 'https://github.com/example/my-plugin.git' },
    });
    fireEvent.change(screen.getByLabelText('Subdirectory paths (optional, comma-separated)'), {
      target: { value: 'plugins/demo' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(onChange).toHaveBeenLastCalledWith([
      {
        kind: 'claude-plugin',
        url: 'https://github.com/example/my-plugin.git',
        protocol: 'https',
        depth: 1,
        branch: 'main',
        paths: ['plugins/demo'],
      },
    ]);
    view.unmount();

    render(
      <TestRouter>
        <AgentPackagesField
          id="pkg-pi"
          value={[]}
          onChange={vi.fn()}
          onInvalid={() => undefined}
          disabled={false}
          personalPlugins={PERSONAL_PLUGINS}
          supportedKinds={[]}
        />
      </TestRouter>,
    );
    expect(screen.getByTestId('agent-packages-unsupported')).toBeTruthy();
  });
});
