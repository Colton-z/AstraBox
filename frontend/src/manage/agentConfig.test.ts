// The create form starts from the values the server would store.
import { describe, expect, it } from 'vitest';

import type { AgentConfig, FormSchema } from '../types';
import { buildAgentDraft, buildClonedAgentDraft } from './agentConfig';

const schemaWithCapacityDefault = (value: number | undefined): FormSchema => ({
  version: 1,
  groups: [{ id: 'runtime' }],
  fields: [
    { key: 'model', type: 'string', group: 'model', required: true },
    {
      key: 'prepared_capacity',
      type: 'integer',
      group: 'runtime',
      advanced: true,
      ...(value === undefined ? {} : { default: value }),
    },
  ],
});

describe('buildAgentDraft', () => {
  it('shows one prepared unit when this deployment creates Agents prewarmed', () => {
    expect(buildAgentDraft(schemaWithCapacityDefault(1)).prepared_capacity).toBe(1);
  });

  it('shows no prepared capacity when this deployment cannot prewarm', () => {
    expect(buildAgentDraft(schemaWithCapacityDefault(0)).prepared_capacity).toBe(0);
  });

  it('adds nothing for a field the schema serves no default for', () => {
    expect(buildAgentDraft(schemaWithCapacityDefault(undefined))).toEqual({
      name: '',
      enabled: true,
    });
  });
});

describe('buildClonedAgentDraft', () => {
  it('copies the allowed configuration fields deeply, appends copy suffix, and strips identity/ownership fields', () => {
    const source: AgentConfig = {
      agent_id: 'agent-orig',
      created_by: 'system',
      version: 9,
      model_account_id: 'acct-owner',
      name: 'researcher',
      description: 'Reads papers.',
      use_cases: ['research'],
      categories: ['cat-1'],
      model: 'claude-sonnet-4-5',
      system: 'Be thorough.',
      claude_options: { max_turns: 10 },
      skills: ['skill-a'],
      mcp_servers: { docs: { type: 'http', url: 'https://mcp.example.com/docs' } },
      artifacts_enabled: false,
      default_repo: { url: 'https://github.com/org/repo' },
      packages: [{ name: 'pytest' }],
      runtime_profile_name: 'default',
      admins: ['other-admin'],
      allowed_user_ids: ['other-user'],
    };

    const cloned = buildClonedAgentDraft(schemaWithCapacityDefault(2), source, ' (copy)');

    expect(cloned.name).toBe('researcher (copy)');
    expect(cloned.prepared_capacity).toBe(2);
    expect(cloned.enabled).toBe(true);
    expect(cloned.description).toBe('Reads papers.');
    expect(cloned.use_cases).toEqual(['research']);
    expect(cloned.categories).toEqual(['cat-1']);
    expect(cloned.model).toBe('claude-sonnet-4-5');
    expect(cloned.system).toBe('Be thorough.');
    expect(cloned.claude_options).toEqual({ max_turns: 10 });
    expect(cloned.skills).toEqual(['skill-a']);
    expect(cloned.mcp_servers).toEqual({ docs: { type: 'http', url: 'https://mcp.example.com/docs' } });
    expect(cloned.artifacts_enabled).toBe(false);
    expect(cloned.default_repo).toEqual({ url: 'https://github.com/org/repo' });
    expect(cloned.packages).toEqual([{ name: 'pytest' }]);
    expect(cloned.runtime_profile_name).toBe('default');

    // Identity, ownership, versioning, owner account binding, and ACLs are stripped.
    expect('agent_id' in cloned).toBe(false);
    expect('created_by' in cloned).toBe(false);
    expect('version' in cloned).toBe(false);
    expect('model_account_id' in cloned).toBe(false);
    expect('admins' in cloned).toBe(false);
    expect('allowed_user_ids' in cloned).toBe(false);

    // Mutating cloned arrays/objects does not mutate source.
    (cloned.use_cases as string[]).push('mutated');
    expect(source.use_cases).toEqual(['research']);
  });
});
